import asyncio
import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import (
    AsyncGenerator,
    Collection,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Union,
    Callable,
    Coroutine,
    Any,
    TypeVar,
    cast,
)

import uuid_utils as uuid
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    UniqueConstraint,
    asc,
    desc,
    distinct,
    false,
    true,
    literal,
    not_,
    or_,
    union_all,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Table,
    Text,
    and_,
    delete,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.sql.elements import BinaryExpression
from sqlalchemy.dialects.postgresql import insert as postgres_upsert
from sqlalchemy.dialects.sqlite import insert as sqlite_upsert
from sqlalchemy.ext.asyncio import AsyncAttrs, AsyncSession
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Load,
    joinedload,
    contains_eager,
    deferred,
    load_only,
    selectinload,
    mapped_column,
    relationship,
    defer,
    undefer,
)
from sqlalchemy.sql import func
import pingpong.schemas as schemas
import logging
from pingpong.log_utils import sanitize_for_log
from pingpong.now import utcnow

logger = logging.getLogger(__name__)


class _UnsetType:
    pass


_UNSET = _UnsetType()

_BILLING_DEFAULT_API_KEY_PROVIDERS = [
    schemas.AIProvider.OPENAI.value,
    schemas.AIProvider.AZURE.value,
]


def generate_lecture_video_interaction_idempotency_key() -> str:
    return f"server-{uuid.uuid7()}"


def generate_lecture_slide_interaction_idempotency_key() -> str:
    return f"server-{uuid.uuid7()}"


class AmbiguousExternalLoginLookupError(ValueError):
    def __init__(
        self,
        lookup_index: int,
        lookup_item: schemas.ExternalLoginLookupItem,
        user_ids: list[int],
    ):
        self.lookup_index = lookup_index
        self.lookup_item = lookup_item
        self.user_ids = user_ids
        provider = lookup_item.provider if lookup_item.provider else "<none>"
        provider_id = (
            str(lookup_item.provider_id)
            if lookup_item.provider_id is not None
            else "<none>"
        )
        super().__init__(
            "Ambiguous external login lookup at index "
            f"{lookup_index} (provider={provider}, provider_id={provider_id}, "
            f"identifier={lookup_item.identifier}). Matched user ids: {user_ids}"
        )


class ClassCredentialAlreadyExistsError(ValueError):
    pass


T = TypeVar("T")


def _strip_nulls(value: T) -> T:
    if isinstance(value, str):
        return cast(T, value.replace("\x00", ""))
    return value


def _sanitize_str_fields(data: dict) -> dict:
    return {key: _strip_nulls(value) for key, value in data.items()}


def _get_upsert_stmt(session: AsyncSession):
    """Get the appropriate upsert statement for the current database."""
    dialect = session.bind.dialect.name
    if dialect == "postgresql":
        return postgres_upsert
    if dialect == "sqlite":
        return sqlite_upsert
    raise NotImplementedError(f"Upsert not implemented for {dialect}")


class Base(AsyncAttrs, DeclarativeBase):
    pass


class PeriodicTask(Base):
    __tablename__ = "periodic_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_name = Column(String)
    scheduled_jobs = relationship(
        "ScheduledJob",
        back_populates="task",
    )

    __table_args__ = (Index("idx_task_name", "task_name", unique=True),)

    @classmethod
    async def get_by_task_name(
        cls, session: AsyncSession, task_name: str
    ) -> "PeriodicTask":
        stmt = select(PeriodicTask).where(PeriodicTask.task_name == task_name)
        return await session.scalar(stmt)


class ScheduledJob(Base):
    __tablename__ = "scheduled_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("periodic_tasks.id", ondelete="cascade"), nullable=False
    )
    task = relationship("PeriodicTask", back_populates="scheduled_jobs")
    scheduled_at = Column(DateTime(timezone=True), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("idx_task_id", "task_id"),)

    @classmethod
    async def get_latest_by_task_id(
        cls, session: AsyncSession, task_id: int
    ) -> "ScheduledJob":
        stmt = (
            select(ScheduledJob)
            .where(ScheduledJob.task_id == task_id)
            .order_by(ScheduledJob.scheduled_at.desc())
            .limit(1)
        )
        return await session.scalar(stmt)


class UserClassRole(Base):
    __tablename__ = "users_classes"
    __table_args__ = (UniqueConstraint("user_id", "class_id", name="_user_class_uc"),)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="cascade"), nullable=False, primary_key=True
    )
    class_id: Mapped[int] = mapped_column(
        ForeignKey("classes.id", ondelete="cascade"), nullable=False, primary_key=True
    )
    role = Column(SQLEnum(schemas.Role), nullable=True)
    title: Mapped[Optional[str]]
    lms_tenant: Mapped[Optional[str]]
    lms_type = Column(SQLEnum(schemas.LMSType), nullable=True)
    lti_class_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("lti_classes.id", ondelete="SET NULL"), nullable=True
    )
    user = relationship("User", back_populates="classes")
    class_ = relationship("Class", back_populates="users")
    subscribed_to_summaries = Column(Boolean, server_default="true")
    last_summary_sent_at = Column(DateTime(timezone=True), nullable=True)
    last_summary_empty = Column(Boolean, server_default="false")

    @classmethod
    async def get(
        cls, session: AsyncSession, user_id: int, class_id: int
    ) -> Optional["UserClassRole"]:
        stmt = select(UserClassRole).where(
            and_(
                UserClassRole.user_id == int(user_id),
                UserClassRole.class_id == int(class_id),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_user_ids(
        cls,
        session: AsyncSession,
        user_ids: List[int],
        class_id: int,
        subscribed_only: bool | None = None,
        sent_before: datetime | None = None,
    ) -> List["UserClassRole"]:
        conditions = [
            UserClassRole.user_id.in_(user_ids),
            UserClassRole.class_id == class_id,
        ]
        if subscribed_only:
            conditions.append(UserClassRole.subscribed_to_summaries.is_(True))
        if sent_before:
            conditions.append(
                or_(
                    UserClassRole.last_summary_sent_at.is_(None),
                    UserClassRole.last_summary_sent_at < sent_before,
                )
            )

        stmt = (
            select(UserClassRole)
            .options(joinedload(UserClassRole.user))
            .where(and_(*conditions))
        )
        result = await session.execute(stmt)
        return [row.UserClassRole for row in result]

    @classmethod
    async def mark_as_last_summary_empty(
        cls,
        session: AsyncSession,
        user_ids: List[int],
        class_id: int,
        subscribed_only: bool | None = None,
        sent_before: datetime | None = None,
    ):
        conditions = [
            UserClassRole.user_id.in_(user_ids),
            UserClassRole.class_id == class_id,
        ]
        if subscribed_only:
            conditions.append(UserClassRole.subscribed_to_summaries.is_(True))
        if sent_before:
            conditions.append(
                or_(
                    UserClassRole.last_summary_sent_at.is_(None),
                    UserClassRole.last_summary_sent_at < sent_before,
                )
            )

        stmt = (
            update(UserClassRole)
            .where(and_(*conditions))
            .values(last_summary_empty=True)
        )
        await session.execute(stmt)

    @classmethod
    async def is_subscribed_to_summaries(
        cls, session: AsyncSession, user_id: int, class_id: int
    ) -> bool:
        stmt = select(UserClassRole.subscribed_to_summaries).where(
            and_(UserClassRole.user_id == user_id, UserClassRole.class_id == class_id)
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_activity_summary_subscriptions(
        cls, session: AsyncSession, user_id: int, class_ids: List[int]
    ) -> schemas.ActivitySummarySubscriptions:
        stmt = (
            select(
                UserClassRole.class_id,
                Class.name,
                Class.private,
                UserClassRole.subscribed_to_summaries,
                UserClassRole.last_summary_sent_at,
                UserClassRole.last_summary_empty,
                or_(
                    Class.api_key.isnot(None),
                    Class.api_key_id.isnot(None),
                ).label("class_has_api_key"),
                User.dna_as_create,
                User.dna_as_join,
            )
            .join(Class, Class.id == UserClassRole.class_id)
            .join(User, User.id == UserClassRole.user_id)
            .where(
                and_(
                    UserClassRole.user_id == user_id,
                    UserClassRole.class_id.in_(class_ids),
                )
            )
        )
        result = await session.execute(stmt)
        rows = result.mappings().all()

        if not rows:
            return schemas.ActivitySummarySubscriptions(
                subscriptions=[],
                advanced_opts=schemas.ActivitySummarySubscriptionAdvancedOpts(
                    dna_as_create=False, dna_as_join=False
                ),
            )
        subscriptions = [
            schemas.ActivitySummarySubscription(
                class_id=row["class_id"],
                class_name=row["name"],
                class_private=row["private"],
                class_has_api_key=row["class_has_api_key"],
                subscribed=row["subscribed_to_summaries"],
                last_email_sent=row["last_summary_sent_at"],
                last_summary_empty=row["last_summary_empty"],
            )
            for row in rows
        ]
        opts = schemas.ActivitySummarySubscriptionAdvancedOpts(
            dna_as_create=rows[0]["dna_as_create"],
            dna_as_join=rows[0]["dna_as_join"],
        )
        return schemas.ActivitySummarySubscriptions(
            subscriptions=subscriptions, advanced_opts=opts
        )

    @classmethod
    async def subscribe_to_summaries(
        cls, session: AsyncSession, user_id: int, class_id: int
    ):
        stmt = (
            update(UserClassRole)
            .where(
                and_(
                    UserClassRole.user_id == user_id, UserClassRole.class_id == class_id
                )
            )
            .values(subscribed_to_summaries=True)
        )
        await session.execute(stmt)

    @classmethod
    async def unsubscribe_from_summaries(
        cls, session: AsyncSession, user_id: int, class_id: int
    ):
        stmt = (
            update(UserClassRole)
            .where(
                and_(
                    UserClassRole.user_id == user_id, UserClassRole.class_id == class_id
                )
            )
            .values(subscribed_to_summaries=False)
        )
        await session.execute(stmt)

    @classmethod
    async def unsubscribe_from_all_summaries(cls, session: AsyncSession, user_id: int):
        stmt = (
            update(UserClassRole)
            .where(UserClassRole.user_id == user_id)
            .values(subscribed_to_summaries=False)
        )
        await session.execute(stmt)

    @classmethod
    async def subscribe_to_all_summaries(cls, session: AsyncSession, user_id: int):
        stmt = (
            update(UserClassRole)
            .where(UserClassRole.user_id == user_id)
            .values(subscribed_to_summaries=True)
        )
        await session.execute(stmt)

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        user_id: int,
        class_id: int,
        lms_tenant: str | None = None,
        lms_type: schemas.LMSType | None = None,
        sso_tenant: str | None = None,
        sso_id: str | None = None,
        subscribed_to_summaries: bool = True,
        lti_class_id: int | None = None,
    ) -> "UserClassRole":
        stmt = (
            _get_upsert_stmt(session)(UserClassRole)
            .values(
                user_id=int(user_id),
                class_id=int(class_id),
                lms_tenant=lms_tenant,
                lms_type=lms_type,
                subscribed_to_summaries=subscribed_to_summaries,
                lti_class_id=lti_class_id,
            )
            .on_conflict_do_update(
                index_elements=[UserClassRole.user_id, UserClassRole.class_id],
                set_=dict(
                    lms_tenant=lms_tenant,
                    lms_type=lms_type,
                    subscribed_to_summaries=(
                        subscribed_to_summaries or UserClassRole.subscribed_to_summaries
                    ),
                    lti_class_id=lti_class_id,
                ),
            )
            .returning(UserClassRole)
        )
        result = await session.scalar(stmt)
        if sso_tenant and sso_id:
            logger.info(
                f"ELDEBUG: (UserClassRole.create) ExternalLogin RID before {sso_tenant}, {sso_id}, {user_id} creation: {await ExternalLogin.get_last_row_id(session)}"
            )
            await ExternalLogin.create_or_update(
                session, user_id, sso_tenant, sso_id, called_by="UserClassRole.create"
            )
            logger.info(
                f"ELDEBUG: (UserClassRole.create) ExternalLogin RID after {sso_tenant}, {sso_id}, {user_id} creation: {await ExternalLogin.get_last_row_id(session)}"
            )
        return result

    @classmethod
    async def delete(cls, session: AsyncSession, user_id: int, class_id: int) -> None:
        stmt = delete(UserClassRole).where(
            and_(
                UserClassRole.user_id == int(user_id),
                UserClassRole.class_id == int(class_id),
            )
        )
        await session.execute(stmt)
        return None

    @classmethod
    async def delete_from_sync_list(
        cls,
        session: AsyncSession,
        class_id: int,
        newly_synced: list[int],
        lms_tenant: str,
        lms_type: schemas.LMSType,
    ) -> list[int]:
        """
        Removes `UserClassRole`s from LMS course members who were previously synced with a specific LMS tenant but were not returned in the current sync.

        Args:
            session (AsyncSession): The DB Session to use for executing DB statements.
            class_id (int): The ID of the class being synced.
            newly_synced (list[int]): The list of all user ids returned by the current sync.
            lms (str): The LMS tenant the sync was performed on.

        Returns:
            list[int]: List of user ids that were removed as they were not included in the current LMS tenant sync. Can be used to remove the relevant permissions for users.
        """
        stmt = select(UserClassRole).where(
            and_(
                UserClassRole.class_id == int(class_id),
                UserClassRole.lms_tenant == lms_tenant,
                UserClassRole.lms_type == lms_type,
            )
        )
        result = await session.execute(stmt)
        users = [row.UserClassRole.user_id for row in result]
        users_to_delete = list(set(users) - set(newly_synced))
        stmt_ = delete(UserClassRole).where(
            and_(
                UserClassRole.class_id == int(class_id),
                UserClassRole.user_id.in_(users_to_delete),
            )
        )
        await session.execute(stmt_)
        return users_to_delete

    @classmethod
    async def delete_from_sync_list_lti(
        cls,
        session: AsyncSession,
        class_id: int,
        newly_synced: list[int],
        lti_class_id: int,
        lms_type: schemas.LMSType,
    ) -> list[int]:
        """
        Removes `UserClassRole`s from LMS course members who were previously synced with a specific LTI tenant but were not returned in the current sync.

        Args:
            session (AsyncSession): The DB Session to use for executing DB statements.
            class_id (int): The ID of the class being synced.
            newly_synced (list[int]): The list of all user ids returned by the current sync.
            lms (str): The LMS tenant the sync was performed on.

        Returns:
            list[int]: List of user ids that were removed as they were not included in the current LMS tenant sync. Can be used to remove the relevant permissions for users.
        """
        stmt = select(UserClassRole).where(
            and_(
                UserClassRole.class_id == int(class_id),
                UserClassRole.lti_class_id == lti_class_id,
                UserClassRole.lms_type == lms_type,
            )
        )
        result = await session.execute(stmt)
        users = [row.UserClassRole.user_id for row in result]
        users_to_delete = list(set(users) - set(newly_synced))
        stmt_ = delete(UserClassRole).where(
            and_(
                UserClassRole.class_id == int(class_id),
                UserClassRole.user_id.in_(users_to_delete),
            )
        )
        await session.execute(stmt_)
        return users_to_delete


class UserInstitutionRole(Base):
    __tablename__ = "users_institutions"
    __table_args__ = (
        UniqueConstraint("user_id", "institution_id", name="_user_inst_uc"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, primary_key=True
    )
    institution_id: Mapped[int] = mapped_column(
        ForeignKey("institutions.id"), nullable=False, primary_key=True
    )
    role = Column(SQLEnum(schemas.Role), nullable=True)
    title: Mapped[Optional[str]]
    user = relationship("User", back_populates="institutions")
    institution = relationship("Institution", back_populates="users")


user_thread_association = Table(
    "users_threads",
    Base.metadata,
    Column("user_id", Integer, ForeignKey("users.id")),
    Column("thread_id", Integer, ForeignKey("threads.id")),
    Index("user_thread_idx", "user_id", "thread_id", unique=True),
)


agreement_policy_external_login_association = Table(
    "agreement_policies_external_logins",
    Base.metadata,
    Column("agreement_policy_id", Integer, ForeignKey("agreement_policies.id")),
    Column("provider_id", Integer, ForeignKey("external_login_providers.id")),
    Index(
        "agreement_policy_external_login_idx",
        "agreement_policy_id",
        "provider_id",
        unique=True,
    ),
)


class Agreement(Base):
    """
    Represents an Agreement that defines the terms provided to users. An
    Agreement includes an administrative name, and the HTML text of the agreement.
    May have multiple associated AgreementPolicy records.
    Once used by at least one AgreementPolicy, the Agreement should be read-only.

    Attributes:
      id (int): Unique identifier for the agreement.
      name (str): The administrative name of the agreement.
      body (str): The HTML content containing the text of the agreement.
      created (datetime): Timestamp when the agreement was first created.
      updated (datetime): Timestamp when the agreement was last updated.
    """

    __tablename__ = "agreements"

    id: Mapped[int] = mapped_column(primary_key=True)

    name = Column(String, nullable=False)
    body = Column(String, nullable=False)

    policies = relationship("AgreementPolicy", back_populates="agreement")
    acceptances = relationship("AgreementAcceptance", back_populates="agreement")

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "Agreement":
        stmt = select(Agreement).where(Agreement.id == id_)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_policies(
        cls, session: AsyncSession, id_: int
    ) -> "Agreement":
        stmt = (
            select(Agreement)
            .where(Agreement.id == id_)
            .options(selectinload(Agreement.policies).load_only(AgreementPolicy.id))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_all(cls, session: AsyncSession) -> list["Agreement"]:
        stmt = select(Agreement)
        result = await session.execute(stmt)
        return [row.Agreement for row in result]

    @classmethod
    async def get_by_policy_id(
        cls, session: AsyncSession, policy_id: int
    ) -> "Agreement":
        stmt = select(Agreement).where(
            Agreement.policies.any(AgreementPolicy.id == policy_id)
        )
        return await session.scalar(stmt)

    @classmethod
    async def create(
        cls, session: AsyncSession, data: schemas.CreateAgreementRequest
    ) -> "Agreement":
        agreement = Agreement(name=data.name, body=data.body)
        session.add(agreement)
        await session.flush()
        await session.refresh(agreement)
        return agreement


class AgreementPolicy(Base):
    """
    Represents a policy for an agreement. An AgreementPolicy defines when
    and under what conditions an agreement is applicable to users.

    Attributes:
      id (int): Unique identifier for the agreement policy.
      name (str): The unique name of the policy within an agreement.
      agreement_id (int): Foreign key that references the associated Agreement.
      agreement (Agreement): The related Agreement instance.
      not_before (datetime): Policy's start datetime - the policy does not apply before this time.
      not_after (datetime): Policy's expiry datetime - the policy does not apply after this time.
      apply_to_all (bool): Indicates if the policy applies universally to all users.
      limit_to_providers (List[ExternalLoginProvider]): A list of external login providers to which the policy is limited. The policy applies only to users with an ExternalLogin from at least one of these providers.
      created (datetime): Timestamp indicating when the policy was created.
      updated (datetime): Timestamp indicating when the policy was last updated.
    """

    __tablename__ = "agreement_policies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name = Column(String, nullable=False)

    agreement_id: Mapped[int] = mapped_column(
        ForeignKey("agreements.id", ondelete="cascade"), nullable=False, index=True
    )
    agreement = relationship("Agreement", back_populates="policies")

    not_before = Column(DateTime(timezone=True), nullable=True)
    not_after = Column(DateTime(timezone=True), nullable=True)

    apply_to_all = Column(Boolean, default=False)
    limit_to_providers = relationship(
        "ExternalLoginProvider",
        secondary=agreement_policy_external_login_association,
        back_populates="agreement_policies",
    )

    acceptances = relationship("AgreementAcceptance", back_populates="policy")

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @staticmethod
    def eligibility_conditions(user_id: int) -> BinaryExpression[bool]:
        """
        Finds Agreement records that satisfy the following conditions:
        - The AgreementPolicy has a linked Agreement.
        - If the AgreementPolicy has a not_before or not_after time range, the current time must be in the allowed range.
        - There is no matching AgreementAcceptance record for the user for the Agreement ID.
        - The policy “applies” to the user, meaning that either:
            - its `apply_to_all` flag is True, or
            - if the policy is limited to a particular set of external login providers then the user must have at least one ExternalLogin with one of those providers.
        """
        return and_(
            AgreementPolicy.agreement_id.is_not(None),
            or_(
                AgreementPolicy.not_before.is_not(None),
                AgreementPolicy.not_before <= func.now(),
            ),
            or_(
                AgreementPolicy.not_after.is_(None),
                AgreementPolicy.not_after >= func.now(),
            ),
            not_(
                select(AgreementAcceptance.id)
                .where(
                    AgreementAcceptance.agreement_id == AgreementPolicy.agreement_id,
                    AgreementAcceptance.user_id == user_id,
                )
                .exists()
            ),
            or_(
                AgreementPolicy.apply_to_all,
                AgreementPolicy.limit_to_providers.any(
                    ExternalLoginProvider.external_logins.any(
                        ExternalLogin.user_id == user_id
                    )
                ),
            ),
        )

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "AgreementPolicy":
        stmt = select(AgreementPolicy).where(AgreementPolicy.id == id_)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_if_eligible(
        cls, session: AsyncSession, id_: int, user_id: int
    ) -> "AgreementPolicy":
        stmt = (
            select(AgreementPolicy)
            .where(AgreementPolicy.id == id_)
            .where(cls.eligibility_conditions(user_id))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_all(cls, session: AsyncSession) -> list["AgreementPolicy"]:
        stmt = select(AgreementPolicy).options(
            selectinload(AgreementPolicy.agreement).load_only(
                Agreement.id, Agreement.name
            )
        )
        result = await session.execute(stmt)
        return [row.AgreementPolicy for row in result]

    @classmethod
    async def get_by_id_with_external_logins(
        cls, session: AsyncSession, id_: int
    ) -> "AgreementPolicy":
        stmt = (
            select(AgreementPolicy)
            .where(AgreementPolicy.id == id_)
            .options(
                selectinload(AgreementPolicy.limit_to_providers).load_only(
                    ExternalLoginProvider.id
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_pending_agreement_by_user_id(
        cls, session: AsyncSession, user_id: int
    ) -> int | None:
        """
        Returns the ID of the first pending Agreement for a user.

        Attributes:
            user_id (int): The ID of the user for whom to retrieve pending agreements.

        Returns:
            agreement_id (int | None): The ID of the first pending Agreement, or None if no pending agreements exist.

        Finds Agreement records that satisfy the following conditions:
        - If the AgreementPolicy has a not_before or not_after time range, the current time must be in the allowed range.
        - There is no matching AgreementAcceptance record for the user for the Agreement ID.
        - The policy “applies” to the user, meaning that either:
            - its `apply_to_all` flag is True, or
            - if the policy is limited to a particular set of external login providers then the user must have at least one ExternalLogin with one of those providers.

        Returns the ID of the first matching Agreement, or None if no such policy exists.
        """

        stmt = (
            select(AgreementPolicy.id)
            .where(*cls.eligibility_conditions(user_id))
            .order_by(AgreementPolicy.created.asc())
            .limit(1)
        )

        result = await session.scalar(stmt)
        return result


class AgreementAcceptance(Base):
    """
    Represents a user's acceptance of an agreement under a specific policy.

    Attributes:
      id (int): Unique identifier for the acceptance record.
      user_id (int): Foreign key referencing the user who accepted the agreement.
      agreement_id (int): Foreign key referencing the accepted Agreement.
      agreement (Agreement): The related Agreement instance.
      policy_id (int): Foreign key referencing the AgreementPolicy under which the agreement was accepted.
      policy (AgreementPolicy): The related AgreementPolicy instance.
      accepted_at (datetime): Timestamp when the user accepted the agreement.
    """

    __tablename__ = "agreement_acceptances"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, index=True
    )
    user = relationship("User", back_populates="acceptances")

    agreement_id: Mapped[int] = mapped_column(
        ForeignKey("agreements.id"), nullable=False, index=True
    )
    agreement = relationship("Agreement", back_populates="acceptances")

    policy_id: Mapped[int] = mapped_column(
        ForeignKey("agreement_policies.id"), nullable=False, index=True
    )
    policy = relationship("AgreementPolicy", back_populates="acceptances")

    accepted_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "agreement_id", name="_user_agreement_uc"),
    )

    @classmethod
    async def accept_agreement(
        cls, session: AsyncSession, user_id: int, agreement_id: int, policy_id: int
    ) -> None:
        stmt = (
            _get_upsert_stmt(session)(AgreementAcceptance)
            .values(
                user_id=user_id,
                agreement_id=agreement_id,
                policy_id=policy_id,
            )
            .on_conflict_do_nothing(
                index_elements=["user_id", "agreement_id"],
            )
        )
        return await session.scalar(stmt)


class ExternalLoginProvider(Base):
    __tablename__ = "external_login_providers"
    __table_args__ = (Index("ix_external_login_providers_name", "name", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name = Column(String, nullable=False)
    display_name = Column(String, nullable=True)
    description = Column(String, nullable=True)
    icon = Column(String, nullable=True)
    internal_only = Column(Boolean, nullable=False, server_default="false")
    external_logins: Mapped[List["ExternalLogin"]] = relationship(
        "ExternalLogin", back_populates="provider_obj"
    )
    agreement_policies: Mapped[List["AgreementPolicy"]] = relationship(
        "AgreementPolicy",
        secondary=agreement_policy_external_login_association,
        back_populates="limit_to_providers",
    )

    @classmethod
    async def get_by_name(
        cls, session: AsyncSession, name: str
    ) -> "ExternalLoginProvider":
        stmt = select(ExternalLoginProvider).where(ExternalLoginProvider.name == name)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "ExternalLoginProvider":
        stmt = select(ExternalLoginProvider).where(ExternalLoginProvider.id == id_)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_ids(
        cls, session: AsyncSession, ids: list[int]
    ) -> list["ExternalLoginProvider"]:
        stmt = select(ExternalLoginProvider).where(ExternalLoginProvider.id.in_(ids))
        result = await session.execute(stmt)
        return [row.ExternalLoginProvider for row in result]

    @classmethod
    async def get_or_create_by_name(
        cls,
        session: AsyncSession,
        name: str,
        display_name: str | None = None,
        description: str | None = None,
        icon: str | None = None,
        internal_only: bool = False,
    ) -> "ExternalLoginProvider":
        existing = await cls.get_by_name(session, name)
        if existing:
            return existing
        provider = ExternalLoginProvider(
            name=name,
            description=description,
            display_name=display_name,
            icon=icon,
            internal_only=internal_only,
        )
        session.add(provider)
        await session.flush()
        await session.refresh(provider)
        return provider

    @classmethod
    async def get_all(cls, session: AsyncSession) -> list["ExternalLoginProvider"]:
        stmt = select(ExternalLoginProvider)
        result = await session.execute(stmt)
        return [row.ExternalLoginProvider for row in result]


class ExternalLogin(Base):
    __tablename__ = "external_logins"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    user = relationship("User", back_populates="external_logins")
    provider_id = Column(
        Integer, ForeignKey("external_login_providers.id"), nullable=True
    )
    provider_obj = relationship(
        "ExternalLoginProvider", back_populates="external_logins"
    )
    provider = Column(String, nullable=False)
    identifier = Column(String, nullable=False)

    # Add an index to help with lookups
    __table_args__ = (
        Index("idx_user_provider", "user_id", "provider"),
        Index("idx_user_provider_id", "user_id", "provider_id"),
        Index("idx_provider_identifier", "provider", "identifier"),
        Index("idx_provider_id_identifier", "provider_id", "identifier"),
        UniqueConstraint(
            "provider", "identifier", name="uq_external_logins_provider_identifier"
        ),
        UniqueConstraint(
            "provider_id",
            "identifier",
            name="uq_external_logins_provider_id_identifier_global",
        ),
        UniqueConstraint(
            "user_id", "provider", "identifier", name="uq_user_provider_identifier"
        ),
        UniqueConstraint(
            "user_id",
            "provider_id",
            "identifier",
            name="uq_user_provider_id_identifier",
        ),
    )

    @classmethod
    async def get_last_row_id(cls, session: AsyncSession) -> int | None:
        stmt = select(func.max(ExternalLogin.id))
        result = await session.scalar(stmt)
        return result

    @classmethod
    async def create_or_update(
        cls,
        session: AsyncSession,
        user_id: int,
        provider: str,
        identifier: str,
        called_by: str | None = None,
        replace_existing: bool = True,
    ) -> bool:
        provider_ = await ExternalLoginProvider.get_or_create_by_name(session, provider)
        if provider not in {"email"}:
            if replace_existing:
                conflicting_user_id = await session.scalar(
                    select(ExternalLogin.user_id).where(
                        and_(
                            ExternalLogin.identifier == identifier,
                            or_(
                                ExternalLogin.provider_id == provider_.id,
                                ExternalLogin.provider == provider,
                            ),
                            ExternalLogin.user_id != user_id,
                        )
                    )
                )
                if conflicting_user_id is not None:
                    return False
                # For other providers, first check if a record exists
                stmt = select(ExternalLogin).where(
                    and_(
                        ExternalLogin.user_id == user_id,
                        or_(
                            ExternalLogin.provider == provider,
                            ExternalLogin.provider_id == provider_.id,
                        ),
                    )
                )
                existing = await session.scalar(stmt)

                if existing:
                    existing.identifier = identifier
                    existing.provider = provider
                    existing.provider_id = provider_.id
                    session.add(existing)
                    await session.flush()
                    return True
                else:
                    stmt = (
                        _get_upsert_stmt(session)(ExternalLogin)
                        .values(
                            user_id=user_id,
                            provider=provider,
                            identifier=identifier,
                            provider_id=provider_.id,
                        )
                        .on_conflict_do_nothing()
                    )
                    result = await session.execute(stmt)
                    if called_by and result.rowcount > 0:
                        logger.info(
                            "ELDEBUG: (%s) Creating new external login for user %s with provider %s and identifier %s",
                            sanitize_for_log(called_by),
                            sanitize_for_log(user_id),
                            sanitize_for_log(provider),
                            sanitize_for_log(identifier),
                        )
                    return result.rowcount > 0
            else:
                # For non-email providers, when replace_existing=False keep one row
                # per unique identifier. This supports LTI issuer/sub history.
                stmt = (
                    _get_upsert_stmt(session)(ExternalLogin)
                    .values(
                        user_id=user_id,
                        provider=provider,
                        provider_id=provider_.id,
                        identifier=identifier,
                    )
                    .on_conflict_do_nothing()
                )
                result = await session.execute(stmt)
                if result.rowcount == 0:
                    existing_for_identifier = await session.scalar(
                        select(ExternalLogin).where(
                            and_(
                                or_(
                                    ExternalLogin.provider_id == provider_.id,
                                    ExternalLogin.provider == provider,
                                ),
                                ExternalLogin.identifier == identifier,
                                ExternalLogin.user_id == user_id,
                            )
                        )
                    )
                    if existing_for_identifier:
                        existing_for_identifier.provider_id = provider_.id
                        existing_for_identifier.provider = provider
                        session.add(existing_for_identifier)
                        await session.flush()
                        return True
                if called_by and result.rowcount > 0:
                    logger.info(
                        "ELDEBUG: (%s) Upserting external login for user %s provider=%s identifier=%s",
                        sanitize_for_log(called_by),
                        sanitize_for_log(user_id),
                        sanitize_for_log(provider),
                        sanitize_for_log(identifier),
                    )
                return result.rowcount > 0
        else:
            # For email provider, always create a new record if it doesn't exist
            # and it's not being used by another user. This allows multiple
            # 'email' provider identifiers for the same user.
            email_to_add = identifier.lower().strip()
            conflicting_user = await User.get_by_email_sso(
                session, identifier, "email", email_to_add
            )
            if conflicting_user and conflicting_user.id != user_id:
                raise ValueError(f"Email {email_to_add} is already in use.")

            # Do not add a duplicate record for the same user
            stmt = (
                _get_upsert_stmt(session)(ExternalLogin)
                .values(
                    user_id=user_id,
                    provider=provider,
                    provider_id=provider_.id,
                    identifier=email_to_add,
                )
                .on_conflict_do_nothing()
            )
            result = await session.execute(stmt)
            if result.rowcount == 0:
                existing_email_login = await session.scalar(
                    select(ExternalLogin).where(
                        and_(
                            ExternalLogin.provider_id == provider_.id,
                            ExternalLogin.identifier == email_to_add,
                        )
                    )
                )
                if existing_email_login and existing_email_login.user_id != user_id:
                    raise ValueError(f"Email {email_to_add} is already in use.")
            return result.rowcount > 0

    @classmethod
    async def accounts_to_merge(
        cls, session: AsyncSession, user_id: int, provider: str, identifier: str
    ) -> list[int]:
        stmt_ = (
            select(ExternalLogin.user_id)
            .join(ExternalLoginProvider)
            .where(
                and_(
                    or_(
                        ExternalLogin.provider == provider,
                        ExternalLoginProvider.name == provider,
                    ),
                    ExternalLogin.identifier == identifier,
                    ExternalLogin.user_id != user_id,
                )
            )
        )
        result = await session.execute(stmt_)
        return list(set(row[0] for row in result))

    @classmethod
    async def get_secondary_emails_by_user_id(
        cls, session: AsyncSession, user_id: int
    ) -> list["ExternalLogin"]:
        stmt = (
            select(ExternalLogin)
            .join(ExternalLoginProvider)
            .where(
                and_(
                    ExternalLogin.user_id == user_id,
                    or_(
                        ExternalLogin.provider == "email",
                        ExternalLoginProvider.name == "email",
                    ),
                )
            )
        )
        result = await session.execute(stmt)
        return [row.ExternalLogin for row in result]

    @classmethod
    async def delete_secondary_email(
        cls, session: AsyncSession, user_id: int, email: str
    ) -> None:
        provider_is_email = (
            select(ExternalLoginProvider.id)
            .where(
                ExternalLoginProvider.id == ExternalLogin.provider_id,
                ExternalLoginProvider.name == "email",
            )
            .exists()
        )

        result = await session.execute(
            delete(ExternalLogin).where(
                and_(
                    ExternalLogin.user_id == user_id,
                    or_(ExternalLogin.provider == "email", provider_is_email),
                    ExternalLogin.identifier == email,
                )
            )
        )
        if result.rowcount == 0:
            raise ValueError(f"No secondary email {email} found for user {user_id}")
        return None

    @classmethod
    async def get_all_providers(cls, session: AsyncSession) -> list[str]:
        stmt = select(ExternalLogin.provider).distinct()
        result = await session.execute(stmt)
        return [row[0] for row in result]

    @classmethod
    async def migrate_provider_by_name(
        cls, session: AsyncSession, provider: str
    ) -> None:
        provider_ = await ExternalLoginProvider.get_or_create_by_name(session, provider)
        stmt = (
            update(ExternalLogin)
            .where(
                ExternalLogin.provider == provider, ExternalLogin.provider_id.is_(None)
            )
            .values(provider_id=provider_.id)
        )
        await session.execute(stmt)

    @classmethod
    async def missing_provider_ids(
        cls, session: AsyncSession
    ) -> AsyncGenerator["ExternalLogin", None]:
        stmt = select(ExternalLogin).where(ExternalLogin.provider_id.is_(None))
        for row in await session.execute(stmt):
            yield row.ExternalLogin

    @classmethod
    async def get_cross_user_identifier_conflicts(
        cls, session: AsyncSession, include_email: bool = False
    ) -> list[dict[str, Any]]:
        duplicate_keys_stmt = (
            select(
                ExternalLogin.provider_id,
                ExternalLoginProvider.name,
                ExternalLogin.identifier,
            )
            .join(
                ExternalLoginProvider,
                ExternalLogin.provider_id == ExternalLoginProvider.id,
            )
            .where(ExternalLogin.provider_id.is_not(None))
            .group_by(
                ExternalLogin.provider_id,
                ExternalLoginProvider.name,
                ExternalLogin.identifier,
            )
            .having(func.count(distinct(ExternalLogin.user_id)) > 1)
            .order_by(
                ExternalLoginProvider.name.asc(),
                ExternalLogin.identifier.asc(),
            )
        )
        if not include_email:
            duplicate_keys_stmt = duplicate_keys_stmt.where(
                ExternalLoginProvider.name != "email"
            )

        duplicate_rows = (await session.execute(duplicate_keys_stmt)).all()
        conflicts: list[dict[str, Any]] = []
        for provider_id, provider_name, identifier in duplicate_rows:
            users_stmt = (
                select(
                    User.id,
                    User.email,
                )
                .join(ExternalLogin, ExternalLogin.user_id == User.id)
                .where(
                    ExternalLogin.provider_id == provider_id,
                    ExternalLogin.identifier == identifier,
                )
                .distinct()
                .order_by(User.id.asc())
            )
            users = [
                {"id": user_id, "email": email}
                for user_id, email in await session.execute(users_stmt)
            ]
            conflicts.append(
                {
                    "provider_id": provider_id,
                    "provider": provider_name,
                    "identifier": identifier,
                    "user_ids": [user["id"] for user in users],
                    "users": users,
                }
            )

        return conflicts


class ConnectorConfig(Base):
    __tablename__ = "connector_configs"
    __table_args__ = (
        Index(
            "uq_connector_configs_service_account_scope",
            "service",
            "account_scope",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    service = Column(String, nullable=False)
    account_scope = Column(String, nullable=False)
    display_name = Column(String, nullable=False)
    host = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    client_secret = Column(String, nullable=False)
    enabled = Column(Boolean, nullable=False, server_default="true")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user_connectors = relationship("UserConnector", back_populates="connector_config")

    @classmethod
    async def list_all(cls, session: AsyncSession) -> list["ConnectorConfig"]:
        stmt = select(ConnectorConfig)
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "ConnectorConfig | None":
        stmt = select(ConnectorConfig).where(ConnectorConfig.id == id_)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    @classmethod
    async def get_by_service_and_account_scope(
        cls, session: AsyncSession, service: str, account_scope: str
    ) -> "ConnectorConfig | None":
        stmt = select(ConnectorConfig).where(
            ConnectorConfig.service == service,
            ConnectorConfig.account_scope == account_scope,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()


class UserConnector(Base):
    __tablename__ = "user_connectors"
    # Deliberate: NO ondelete="CASCADE" on user_id. Deleting via DB cascade
    # would silently drop rows without going through the connector's revoke
    # path, leaving upstream tokens valid on the provider side. The user
    # deletion flow must iterate user.connectors, call revoke(), then delete.
    __table_args__ = (
        # Identity-aware connectors may store multiple rows for the same
        # (user, connector_config) as long as each row has a distinct
        # external_user_id. Connectors that cannot resolve a stable provider
        # identity keep the one-row-per-config behavior.
        Index(
            "uq_user_connector_config_no_identity",
            "user_id",
            "connector_config_id",
            unique=True,
            postgresql_where=text("external_user_id IS NULL"),
            sqlite_where=text("external_user_id IS NULL"),
        ),
        Index(
            "uq_user_connector_config_identity",
            "user_id",
            "connector_config_id",
            "external_user_id",
            unique=True,
            postgresql_where=text("external_user_id IS NOT NULL"),
            sqlite_where=text("external_user_id IS NOT NULL"),
        ),
        Index("idx_user_connectors_user_id", "user_id"),
        Index("idx_user_connectors_connector_config_id", "connector_config_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    user = relationship("User", back_populates="connectors")
    connector_config_id = Column(
        Integer, ForeignKey("connector_configs.id"), nullable=False
    )
    connector_config = relationship("ConnectorConfig", back_populates="user_connectors")
    service = Column(String, nullable=False)

    access_token = Column(String, nullable=False)
    refresh_token = Column(String, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    scopes = Column(String, nullable=True)

    external_user_id = Column(String, nullable=True)
    external_identity = Column(JSON, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    last_used_at = Column(DateTime(timezone=True), nullable=True)

    @classmethod
    async def get_for_user_connector_config(
        cls,
        session: AsyncSession,
        user_id: int,
        connector_config_id: int,
        external_user_id: str | None = None,
    ) -> "UserConnector | None":
        stmt = select(UserConnector).where(
            UserConnector.user_id == user_id,
            UserConnector.connector_config_id == connector_config_id,
            UserConnector.external_user_id.is_(None)
            if external_user_id is None
            else UserConnector.external_user_id == external_user_id,
        )
        return await session.scalar(stmt)


user_merge_association = Table(
    "users_merged_users",
    Base.metadata,
    Column(
        "user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    ),
    Column("merged_user_id", Integer, nullable=False),
    Index("user_user_id_idx", "user_id", "merged_user_id", unique=True),
)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    safety_identifier_uuid = Column(
        String, nullable=True, default=lambda: str(uuid.uuid4())
    )
    # Name column is deprecated - use first_name and last_name instead
    _name = Column("name", String, nullable=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)
    display_name = Column(String, nullable=True)
    email = Column(String, unique=True)
    state = Column(SQLEnum(schemas.UserState), default=schemas.UserState.UNVERIFIED)
    classes: Mapped[List["UserClassRole"]] = relationship(back_populates="user")
    institutions: Mapped[List["UserInstitutionRole"]] = relationship(
        back_populates="user"
    )
    assistants: Mapped[List["Assistant"]] = relationship(
        "Assistant", back_populates="creator"
    )
    super_admin = Column(Boolean, default=False)
    threads = relationship(
        "Thread", secondary=user_thread_association, back_populates="users"
    )
    external_logins: Mapped[List["ExternalLogin"]] = relationship(
        "ExternalLogin", back_populates="user"
    )
    connectors: Mapped[List["UserConnector"]] = relationship(
        "UserConnector", back_populates="user"
    )
    # Maps to classes in which the user has connected their LMS account
    lms_syncs: Mapped[List["Class"]] = relationship("Class", back_populates="lms_user")
    lti_syncs: Mapped[List["LTIClass"]] = relationship(
        "LTIClass", back_populates="setup_user"
    )
    anonymous_link_id = Column(Integer, ForeignKey("anonymous_links.id"), nullable=True)
    anonymous_link = relationship("AnonymousLink", back_populates="user", uselist=False)
    anonymous_sessions = relationship("AnonymousSession", back_populates="user")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())
    # Do Not Add - Activity Summaries - Groups I Join
    dna_as_join = Column(Boolean, server_default="false")
    # Do Not Add - Activity Summaries - Groups I Create
    dna_as_create = Column(Boolean, server_default="false")
    acceptances = relationship("AgreementAcceptance", back_populates="user")

    @classmethod
    async def create_anonymous_user(
        cls, session: AsyncSession, anonymous_link_id: int
    ) -> "User":
        user = User(anonymous_link_id=anonymous_link_id)
        session.add(user)
        await session.flush()
        await session.refresh(user)
        return user

    @classmethod
    async def update_info(
        cls, session: AsyncSession, user_id: int, data: schemas.UpdateUserInfo
    ) -> "User":
        data_dict = data.model_dump(exclude_none=True)
        stmt = update(User).where(User.id == int(user_id)).values(**data_dict)
        await session.execute(stmt)
        return await User.get_by_id(session, user_id)

    @classmethod
    async def update_dna_as_create(
        cls, session: AsyncSession, user_id: int, value: bool
    ) -> None:
        stmt = update(User).where(User.id == user_id).values(dna_as_create=value)
        await session.execute(stmt)

    @classmethod
    async def update_dna_as_join(
        cls, session: AsyncSession, user_id: int, value: bool
    ) -> None:
        stmt = update(User).where(User.id == user_id).values(dna_as_join=value)
        await session.execute(stmt)

    @classmethod
    async def get_by_email(cls, session: AsyncSession, email: str) -> "User":
        stmt = select(User).where(func.lower(User.email) == func.lower(email))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_email_external_logins_priority(
        cls,
        session: AsyncSession,
        email: str,
        lookup_items: list[schemas.ExternalLoginLookupItem],
    ) -> tuple["User | None", list[int]]:
        normalized_email = email.strip()
        if not normalized_email:
            raise ValueError("Email is required")

        email_match = await cls.get_by_email(session, normalized_email)

        if not lookup_items:
            email_matched_user_ids = [email_match.id] if email_match else []
            return email_match, email_matched_user_ids

        provider_ids_requested = {
            item.provider_id for item in lookup_items if item.provider_id is not None
        }
        provider_names_requested = {
            item.provider.lower().strip()
            for item in lookup_items
            if item.provider is not None and item.provider.strip()
        }

        provider_names_by_id: dict[int, str] = {}
        provider_ids_by_name: dict[str, int] = {}
        provider_filters: list[BinaryExpression] = []
        if provider_ids_requested:
            provider_filters.append(
                ExternalLoginProvider.id.in_(provider_ids_requested)
            )
        if provider_names_requested:
            provider_filters.append(
                func.lower(ExternalLoginProvider.name).in_(provider_names_requested)
            )

        if provider_filters:
            provider_rows = await session.execute(
                select(ExternalLoginProvider.id, ExternalLoginProvider.name).where(
                    or_(*provider_filters)
                )
            )
            for provider_id, provider_name in provider_rows:
                normalized_provider_name = provider_name.lower().strip()
                provider_names_by_id[provider_id] = normalized_provider_name
                provider_ids_by_name[normalized_provider_name] = provider_id

        normalized_lookup_items: list[
            tuple[int, schemas.ExternalLoginLookupItem, str, int]
        ] = []
        for lookup_index, lookup_item in enumerate(lookup_items):
            identifier = lookup_item.identifier.strip()
            if not identifier:
                raise ValueError(
                    f"Lookup item at index {lookup_index} requires an identifier"
                )

            provider_name = (
                lookup_item.provider.lower().strip()
                if lookup_item.provider is not None
                else None
            )
            if provider_name == "":
                provider_name = None

            provider_id = lookup_item.provider_id

            if provider_name is None and provider_id is None:
                raise ValueError(
                    f"Lookup item at index {lookup_index} requires provider or provider_id"
                )

            if provider_id is not None:
                provider_name_from_id = provider_names_by_id.get(provider_id)
                if provider_name_from_id is None:
                    if provider_name is not None:
                        raise ValueError(
                            f"Lookup item at index {lookup_index} has unknown provider_id "
                            f"{provider_id}"
                        )
                    continue

                if provider_name and provider_name != provider_name_from_id:
                    raise ValueError(
                        f"Lookup item at index {lookup_index} has provider "
                        f"{provider_name!r} which does not match provider_id {provider_id}"
                    )

                resolved_provider_id = provider_id
            else:
                resolved_provider_id = (
                    provider_ids_by_name.get(provider_name) if provider_name else None
                )
                if resolved_provider_id is None:
                    continue

            normalized_lookup_items.append(
                (lookup_index, lookup_item, identifier, resolved_provider_id)
            )

        if not normalized_lookup_items:
            email_matched_user_ids = [email_match.id] if email_match else []
            return email_match, email_matched_user_ids

        lookup_indexes_by_pair: dict[tuple[int, str], list[int]] = {}
        lookup_pairs: set[tuple[int, str]] = set()
        for lookup_index, _, identifier, provider_id in normalized_lookup_items:
            key = (provider_id, identifier)
            lookup_pairs.add(key)
            lookup_indexes_by_pair.setdefault(key, []).append(lookup_index)

        matched_rows = await session.execute(
            select(
                ExternalLogin.provider_id,
                ExternalLogin.identifier,
                ExternalLogin.user_id,
            ).where(
                tuple_(ExternalLogin.provider_id, ExternalLogin.identifier).in_(
                    lookup_pairs
                )
            )
        )
        all_matched_user_ids: set[int] = set()
        matched_user_ids_by_lookup_index: dict[int, set[int]] = {}
        for provider_id, identifier, user_id in matched_rows:
            all_matched_user_ids.add(user_id)
            key = (provider_id, identifier)
            for lookup_index in lookup_indexes_by_pair.get(key, []):
                matched_user_ids_by_lookup_index.setdefault(lookup_index, set()).add(
                    user_id
                )

        if email_match:
            all_matched_user_ids.add(email_match.id)

        for lookup_index, lookup_item, *_ in normalized_lookup_items:
            matched_user_ids_for_lookup = matched_user_ids_by_lookup_index.get(
                lookup_index, set()
            )
            if len(matched_user_ids_for_lookup) == 1:
                return (
                    await session.get(User, next(iter(matched_user_ids_for_lookup))),
                    sorted(all_matched_user_ids),
                )
            if len(matched_user_ids_for_lookup) > 1:
                raise AmbiguousExternalLoginLookupError(
                    lookup_index=lookup_index,
                    lookup_item=lookup_item,
                    user_ids=sorted(matched_user_ids_for_lookup),
                )

        return email_match, sorted(all_matched_user_ids)

    @classmethod
    async def get_by_email_sso(
        cls,
        session: AsyncSession,
        email: str,
        provider: str | None,
        identifier: str | None,
    ) -> "User":
        # First attempt: query by email
        stmt_by_email = select(User).where(func.lower(User.email) == func.lower(email))
        user = await session.scalar(stmt_by_email)

        if user or not provider or not identifier:
            return user

        # If user is not found by email, attempt to query by external login
        stmt_by_sso = (
            select(User)
            .join(ExternalLogin)
            .join(ExternalLoginProvider)
            .where(
                and_(
                    or_(
                        ExternalLogin.provider == provider,
                        ExternalLoginProvider.name == provider,
                    ),
                    ExternalLogin.identifier == identifier,
                )
            )
        )

        user_ = await session.scalar(stmt_by_sso)
        return user_

    @classmethod
    async def get_or_create_by_email(
        cls,
        session: AsyncSession,
        email: str,
        initial_state: schemas.UserState = schemas.UserState.UNVERIFIED,
    ) -> "User":
        existing = await cls.get_by_email(session, email)
        if existing:
            return existing
        user = User(email=email, state=initial_state)
        session.add(user)
        await session.flush()
        await session.refresh(user)
        return user

    @classmethod
    async def get_or_create_by_email_sso(
        cls,
        session: AsyncSession,
        email: str,
        provider: str | None,
        identifier: str | None,
        initial_state: schemas.UserState = schemas.UserState.UNVERIFIED,
        display_name: str | None = None,
    ) -> "User":
        if not provider:
            logging.warning(
                f"get_by_email_sso: Provider is missing, identifier is {identifier}"
            )
        if not identifier:
            logging.warning(
                f"get_by_email_sso: Identifier is missing, provider is {provider}"
            )
        existing = await cls.get_by_email_sso(
            session, email, provider=provider, identifier=identifier
        )
        # User already exists
        if existing:
            if provider and identifier:
                logger.info(
                    f"ELDEBUG: (User.get_or_create_by_email_sso) ExternalLogin RID before adding {provider}, {identifier}, {existing.id}: {await ExternalLogin.get_last_row_id(session)}"
                )

                # We might not have the external login information stored
                await ExternalLogin.create_or_update(
                    session,
                    existing.id,
                    provider=provider,
                    identifier=identifier,
                    called_by="User.get_or_create_by_email_sso",
                )

            # Now that we updated the external login, we can return the user
            await session.refresh(existing)
            if provider and identifier:
                logger.info(
                    f"ELDEBUG: (User.get_or_create_by_email_sso, EXISTING user) ExternalLogin RID after adding {provider}, {identifier}, {existing.id}: {await ExternalLogin.get_last_row_id(session)}"
                )
            return existing

        # User does not exist, create a new user
        if provider and identifier:
            logger.info(
                f"ELDEBUG: (User.get_or_create_by_email_sso, NEW user) ExternalLogin RID before adding {provider}, {identifier}: {await ExternalLogin.get_last_row_id(session)}"
            )
            provider_ = await ExternalLoginProvider.get_or_create_by_name(
                session, provider
            )
            user = User(
                email=email,
                state=initial_state,
                external_logins=[
                    ExternalLogin(
                        provider=provider,
                        identifier=identifier,
                        provider_id=provider_.id,
                    )
                ],
                display_name=display_name,
            )
        else:
            user = User(
                email=email,
                state=initial_state,
                display_name=display_name,
            )
        session.add(user)
        await session.flush()
        await session.refresh(user)
        if provider and identifier:
            logger.info(
                f"ELDEBUG: (User.get_or_create_by_email_sso, NEW user) ExternalLogin RID before adding {provider}, {identifier}, {user.id}: {await ExternalLogin.get_last_row_id(session)}"
            )
        return user

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "User":
        stmt = select(User).where(User.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_external_logins_by_id(
        cls, session: AsyncSession, id_: int
    ) -> List["ExternalLogin"]:
        stmt = (
            select(ExternalLogin)
            .where(ExternalLogin.user_id == int(id_))
            .options(selectinload(ExternalLogin.provider_obj))
        )
        result = await session.execute(stmt)
        return result.scalars().all()

    @classmethod
    async def get_by_share_token(
        cls, session: AsyncSession, share_token: str
    ) -> "User":
        stmt = (
            select(User)
            .join(AnonymousLink)
            .options(selectinload(User.anonymous_link))
            .where(
                AnonymousLink.share_token == share_token,
                AnonymousLink.active.is_(True),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_session_token(
        cls, session: AsyncSession, session_token: str
    ) -> tuple["User", "AnonymousSession"] | tuple[None, None]:
        stmt = (
            select(User, AnonymousSession)
            .join(AnonymousSession)
            .join(AnonymousLink)
            .options(selectinload(User.anonymous_link))
            .where(
                AnonymousSession.session_token == session_token,
                AnonymousLink.active.is_(True),
            )
        )
        result = await session.execute(stmt)
        row = result.first()
        if row:
            return row[0], row[1]
        else:
            return None, None

    @classmethod
    async def get_previous_ids_by_id(cls, session: AsyncSession, id: int) -> List[int]:
        result = await session.execute(
            select(user_merge_association.c.merged_user_id).where(
                user_merge_association.c.user_id == id
            )
        )
        merged_user_ids = result.scalars().all()
        return [user_id for user_id in merged_user_ids if user_id is not None]

    @classmethod
    async def get_all_by_id(cls, session: AsyncSession, ids: List[int]) -> List["User"]:
        if not ids:
            return []
        stmt = select(User).where(User.id.in_([int(id_) for id_ in ids]))
        result = await session.execute(stmt)
        return [row.User for row in result]

    @classmethod
    async def get_all_by_id_if_in_class(
        cls, session: AsyncSession, ids: List[int], class_id: int
    ) -> List["User"]:
        if not ids:
            return []

        stmt = (
            select(User)
            .join(UserClassRole)
            .where(
                User.id.in_([int(id_) for id_ in ids]),
                UserClassRole.class_id == class_id,
            )
        )

        result = await session.execute(stmt)
        return [row.User for row in result]

    @classmethod
    async def get_display_name(cls, session: AsyncSession, id_: int) -> str | None:
        stmt = select(User.display_name, User.first_name, User.last_name).where(
            User.id == int(id_)
        )
        response = await session.execute(stmt)
        result = response.first()
        if result:
            return result[0] or f"{result[1]} {result[2]}" or None
        return None

    @classmethod
    async def get_by_emails_check_external_logins(
        cls, session: AsyncSession, emails: List[str]
    ) -> List[int]:
        if not emails:
            return []
        lower_emails = [email.lower() for email in emails]
        stmt = (
            select(User.id)
            .outerjoin(ExternalLogin)
            .outerjoin(
                ExternalLoginProvider,
                ExternalLogin.provider_id == ExternalLoginProvider.id,
            )
            .where(
                or_(
                    func.lower(User.email).in_(lower_emails),
                    and_(
                        func.lower(ExternalLogin.identifier).in_(lower_emails),
                        or_(
                            ExternalLogin.provider == "email",
                            ExternalLoginProvider.name == "email",
                        ),
                    ),
                )
            )
        )
        result = await session.execute(stmt)
        return [row[0] for row in result]


class Institution(Base):
    __tablename__ = "institutions"

    id = Column(Integer, primary_key=True)
    name = Column(String)
    description = Column(String, nullable=True)
    logo = Column(String, nullable=True)
    default_api_key_id = Column(Integer, ForeignKey("api_keys.id"), nullable=True)
    default_api_key_obj = relationship("APIKey", foreign_keys=[default_api_key_id])
    default_lv_narration_tts_api_key_id = Column(
        Integer, ForeignKey("api_keys.id"), nullable=True
    )
    default_lv_narration_tts_api_key_obj = relationship(
        "APIKey", foreign_keys=[default_lv_narration_tts_api_key_id]
    )
    default_lv_manifest_generation_api_key_id = Column(
        Integer, ForeignKey("api_keys.id"), nullable=True
    )
    default_lv_manifest_generation_api_key_obj = relationship(
        "APIKey", foreign_keys=[default_lv_manifest_generation_api_key_id]
    )
    classes = relationship("Class", back_populates="institution")
    users: Mapped[List["UserInstitutionRole"]] = relationship(
        "UserInstitutionRole", back_populates="institution"
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def create(
        cls, session: AsyncSession, data: schemas.CreateInstitution
    ) -> "Institution":
        institution = Institution(**data.dict())
        session.add(institution)
        await session.flush()
        await session.refresh(institution)
        return institution

    @classmethod
    async def get_all_by_id(
        cls, session: AsyncSession, ids: list[int]
    ) -> List["Institution"]:
        if not ids:
            return []
        stmt = select(Institution).where(Institution.id.in_(ids))
        result = await session.execute(stmt)
        return [row.Institution for row in result]

    @classmethod
    async def all_have_default_api_key(
        cls, session: AsyncSession, ids: list[int]
    ) -> bool:
        """Check if all institutions with the given IDs have a default API key configured."""
        if not ids:
            return True
        stmt = (
            select(func.count())
            .select_from(Institution)
            .join(APIKey, Institution.default_api_key_id == APIKey.id)
            .where(
                Institution.id.in_(ids),
                Institution.default_api_key_id.is_not(None),
                APIKey.available_as_default.is_(True),
                APIKey.provider.in_(_BILLING_DEFAULT_API_KEY_PROVIDERS),
            )
        )
        count = await session.scalar(stmt)
        return count == len(ids)

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "Institution":
        stmt = select(Institution).where(Institution.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_all(cls, session: AsyncSession) -> List["Institution"]:
        stmt = select(Institution).order_by(Institution.name.asc())
        result = await session.execute(stmt)
        return [row.Institution for row in result]

    @classmethod
    async def get_all_with_default_api_key(
        cls, session: AsyncSession
    ) -> List["Institution"]:
        stmt = (
            select(Institution)
            .join(APIKey, Institution.default_api_key_id == APIKey.id)
            .where(Institution.default_api_key_id.is_not(None))
            .where(APIKey.available_as_default.is_(True))
            .where(APIKey.provider.in_(_BILLING_DEFAULT_API_KEY_PROVIDERS))
            .order_by(Institution.name.asc())
        )
        result = await session.execute(stmt)
        return [row.Institution for row in result]

    @classmethod
    async def update(
        cls, session: AsyncSession, id_: int, data: schemas.UpdateInstitution
    ) -> "Institution":
        payload = data.model_dump(exclude_none=True)
        if payload:
            stmt = (
                update(Institution).where(Institution.id == int(id_)).values(**payload)
            )
            await session.execute(stmt)
        return await cls.get_by_id(session, id_)


code_interpreter_file_assistant_association = Table(
    "code_interpreter_files_assistants",
    Base.metadata,
    Column("file_id", Integer, ForeignKey("files.id")),
    Column("assistant_id", Integer, ForeignKey("assistants.id")),
    Index(
        "code_interpreter_file_assistant_idx", "file_id", "assistant_id", unique=True
    ),
)

code_interpreter_file_thread_association = Table(
    "code_interpreter_files_threads",
    Base.metadata,
    Column("file_id", Integer, ForeignKey("files.id", ondelete="CASCADE")),
    Column("thread_id", Integer, ForeignKey("threads.id")),
    Index("code_interpreter_file_thread_idx", "file_id", "thread_id", unique=True),
)

image_file_thread_association = Table(
    "image_files_threads",
    Base.metadata,
    Column("file_id", Integer, ForeignKey("files.id")),
    Column("thread_id", Integer, ForeignKey("threads.id")),
    Index("image_file_thread_idx", "file_id", "thread_id", unique=True),
)

file_vector_store_association = Table(
    "file_vector_stores",
    Base.metadata,
    Column("file_id", Integer, ForeignKey("files.id", ondelete="CASCADE")),
    Column("vector_store_id", Integer, ForeignKey("vector_stores.id")),
    Index("file_vector_store_idx", "file_id", "vector_store_id", unique=True),
)

file_class_association = Table(
    "file_classes",
    Base.metadata,
    Column("file_id", Integer, ForeignKey("files.id", ondelete="CASCADE")),
    Column("class_id", Integer, ForeignKey("classes.id", ondelete="CASCADE")),
    Index("file_class_idx", "file_id", "class_id", unique=True),
)

file_search_attachment_association = Table(
    "message_attachments_file_search",
    Base.metadata,
    Column("message_id", Integer, ForeignKey("messages.id", ondelete="CASCADE")),
    Column("file_id", Integer, ForeignKey("files.id", ondelete="CASCADE")),
    Index("message_attachments_file_search_idx", "message_id", "file_id", unique=True),
)

code_interpreter_attachment_association = Table(
    "message_attachments_code_interpreter",
    Base.metadata,
    Column("message_id", Integer, ForeignKey("messages.id", ondelete="CASCADE")),
    Column("file_id", Integer, ForeignKey("files.id", ondelete="CASCADE")),
    Index(
        "message_attachments_code_interpreter_idx", "message_id", "file_id", unique=True
    ),
)

assistant_link_association = Table(
    "assistant_anonymous_links",
    Base.metadata,
    Column("assistant_id", Integer, ForeignKey("assistants.id", ondelete="CASCADE")),
    Column("link_id", Integer, ForeignKey("anonymous_links.id", ondelete="CASCADE")),
    Index("assistant_link_idx", "assistant_id", "link_id", unique=True),
)


class LectureVideoStoredObject(Base):
    __tablename__ = "lecture_video_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    original_filename = Column(String, nullable=False)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    lecture_videos = relationship("LectureVideo", back_populates="stored_object")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        key: str,
        original_filename: str,
        content_type: str,
        content_length: int,
    ) -> "LectureVideoStoredObject":
        stored_object = LectureVideoStoredObject(
            key=key,
            original_filename=original_filename,
            content_type=content_type,
            content_length=content_length,
        )
        session.add(stored_object)
        await session.flush()
        await session.refresh(stored_object)
        return stored_object


class LectureVideoNarrationStoredObject(Base):
    __tablename__ = "lecture_video_narration_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    narrations = relationship("LectureVideoNarration", back_populates="stored_object")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())


class LectureVideoPosterStoredObject(Base):
    __tablename__ = "lecture_video_poster_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=False)
    lecture_videos = relationship("LectureVideo", back_populates="poster_stored_object")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        key: str,
        content_type: str,
    ) -> "LectureVideoPosterStoredObject":
        stored_object = LectureVideoPosterStoredObject(
            key=key,
            content_type=content_type,
        )
        session.add(stored_object)
        await session.flush()
        await session.refresh(stored_object)
        return stored_object


class LectureVideoCaptionStoredObject(Base):
    __tablename__ = "lecture_video_caption_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    lecture_videos = relationship(
        "LectureVideo", back_populates="caption_stored_object"
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        key: str,
        content_type: str,
        content_length: int,
    ) -> "LectureVideoCaptionStoredObject":
        stored_object = LectureVideoCaptionStoredObject(
            key=key,
            content_type=content_type,
            content_length=content_length,
        )
        session.add(stored_object)
        await session.flush()
        await session.refresh(stored_object)
        return stored_object


# Single-select correctness gets its own storage so multi-select can use a
# separate schema later without overloading the same table.
lecture_video_question_single_select_correct_option_association = Table(
    "lecture_video_question_single_select_correct_options",
    Base.metadata,
    Column(
        "question_id",
        Integer,
        ForeignKey("lecture_video_questions.id", ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("option_id", Integer, nullable=False),
    ForeignKeyConstraint(
        ["question_id", "option_id"],
        [
            "lecture_video_question_options.question_id",
            "lecture_video_question_options.id",
        ],
        ondelete="CASCADE",
    ),
)


class LectureVideo(Base):
    __tablename__ = "lecture_videos"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Uploads are class-scoped because upload does not require an assistant to exist yet.
    class_id = Column(Integer, ForeignKey("classes.id"), nullable=True, index=True)
    class_ = relationship("Class", back_populates="lecture_videos")
    stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_video_stored_objects.id",
            name="fk_lecture_videos_stored_object_id_lecture_video_stored_object",
        ),
        nullable=False,
    )
    stored_object = relationship(
        "LectureVideoStoredObject", back_populates="lecture_videos", uselist=False
    )
    poster_stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_video_poster_stored_objects.id",
            name="fk_lecture_videos_poster_stored_object_id",
        ),
        nullable=True,
    )
    poster_stored_object = relationship(
        "LectureVideoPosterStoredObject",
        back_populates="lecture_videos",
        uselist=False,
    )
    caption_stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_video_caption_stored_objects.id",
            name="fk_lecture_videos_caption_stored_object_id",
        ),
        nullable=True,
    )
    caption_stored_object = relationship(
        "LectureVideoCaptionStoredObject",
        back_populates="lecture_videos",
        uselist=False,
    )
    # Immutable provenance pointer to the immediate source snapshot when this
    # lecture video was cloned. This is intentionally not a live FK because
    # obsolete source snapshots are routinely hard-deleted after updates.
    source_lecture_video_id_snapshot = Column(Integer, nullable=True, index=True)
    assistants = relationship("Assistant", back_populates="lecture_video")
    threads = relationship("Thread", back_populates="lecture_video")
    processing_runs = relationship(
        "LectureVideoProcessingRun",
        back_populates="lecture_video",
    )
    questions = relationship(
        "LectureVideoQuestion",
        back_populates="lecture_video",
        cascade="all, delete-orphan",
        order_by="LectureVideoQuestion.position",
    )
    display_name = Column(String)
    voice_id = Column(String, nullable=True)
    manifest_data: Mapped[dict[str, Any] | None] = deferred(
        mapped_column(JSON, nullable=True)
    )
    transcript_data: Mapped[dict[str, Any] | None] = deferred(
        mapped_column(JSON, nullable=True)
    )
    generation_prompt: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))
    video_description_duration_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30_000, server_default="30000"
    )
    manual_manifest: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    manifest_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lecture_video_chat_available: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    status = Column(
        SQLEnum(schemas.LectureVideoStatus),
        nullable=False,
        server_default=schemas.LectureVideoStatus.UPLOADED.name,
    )
    error_message = Column(String, nullable=True)
    uploader_id = Column(Integer, ForeignKey("users.id"), nullable=True, default=None)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        class_id: int | None,
        stored_object_id: int,
        user_id: int | None,
        display_name: str | None = None,
        voice_id: str | None = None,
        manifest_data: dict[str, Any] | None = None,
        transcript_data: dict[str, Any] | None = None,
        generation_prompt: str | None = None,
        video_description_duration_ms: int = 30_000,
        manual_manifest: bool = False,
        manifest_version: int | None = None,
        lecture_video_chat_available: bool = False,
        source_lecture_video_id_snapshot: int | None = None,
        status: schemas.LectureVideoStatus = schemas.LectureVideoStatus.UPLOADED,
        error_message: str | None = None,
        poster_stored_object_id: int | None = None,
        caption_stored_object_id: int | None = None,
    ) -> "LectureVideo":
        lecture_video = LectureVideo(
            class_id=class_id,
            stored_object_id=stored_object_id,
            display_name=display_name,
            voice_id=voice_id,
            manifest_data=manifest_data,
            transcript_data=transcript_data,
            generation_prompt=generation_prompt,
            video_description_duration_ms=video_description_duration_ms,
            manual_manifest=manual_manifest,
            manifest_version=manifest_version,
            lecture_video_chat_available=lecture_video_chat_available,
            source_lecture_video_id_snapshot=source_lecture_video_id_snapshot,
            status=status,
            error_message=error_message,
            uploader_id=user_id,
            poster_stored_object_id=poster_stored_object_id,
            caption_stored_object_id=caption_stored_object_id,
        )
        session.add(lecture_video)
        await session.flush()
        await session.refresh(lecture_video)
        return lecture_video

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureVideo"]:
        stmt = (
            select(LectureVideo)
            .where(LectureVideo.id == id_)
            .options(undefer(LectureVideo.generation_prompt))
            .options(selectinload(LectureVideo.stored_object))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_transcript_data(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureVideo"]:
        stmt = (
            select(LectureVideo)
            .where(LectureVideo.id == id_)
            .options(undefer(LectureVideo.generation_prompt))
            .options(undefer(LectureVideo.transcript_data))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_manifest_context(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureVideo"]:
        stmt = (
            select(LectureVideo)
            .where(LectureVideo.id == id_)
            .options(undefer(LectureVideo.generation_prompt))
            .options(undefer(LectureVideo.manifest_data))
            .options(undefer(LectureVideo.transcript_data))
            .options(selectinload(LectureVideo.stored_object))
            .options(
                selectinload(LectureVideo.questions).selectinload(
                    LectureVideoQuestion.options
                )
            )
            .options(
                selectinload(LectureVideo.questions).selectinload(
                    LectureVideoQuestion.correct_option
                )
            )
            .options(
                selectinload(LectureVideo.questions).selectinload(
                    LectureVideoQuestion.intro_narration
                )
            )
            .options(
                selectinload(LectureVideo.questions)
                .selectinload(LectureVideoQuestion.options)
                .selectinload(LectureVideoQuestionOption.post_narration)
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class(
        cls, session: AsyncSession, id_: int, class_id: int
    ) -> Optional["LectureVideo"]:
        stmt = (
            select(LectureVideo)
            .where(LectureVideo.id == id_, LectureVideo.class_id == class_id)
            .options(undefer(LectureVideo.manifest_data))
            .options(undefer(LectureVideo.generation_prompt))
            .options(selectinload(LectureVideo.stored_object))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_copy_context(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureVideo"]:
        stmt = (
            select(LectureVideo)
            .where(LectureVideo.id == id_)
            .options(undefer(LectureVideo.manifest_data))
            .options(undefer(LectureVideo.transcript_data))
            .options(undefer(LectureVideo.generation_prompt))
            .options(selectinload(LectureVideo.stored_object))
            .options(
                selectinload(LectureVideo.questions).selectinload(
                    LectureVideoQuestion.options
                )
            )
            .options(
                selectinload(LectureVideo.questions).selectinload(
                    LectureVideoQuestion.correct_option
                )
            )
            .options(
                selectinload(LectureVideo.questions)
                .selectinload(LectureVideoQuestion.intro_narration)
                .selectinload(LectureVideoNarration.stored_object)
            )
            .options(
                selectinload(LectureVideo.questions)
                .selectinload(LectureVideoQuestion.options)
                .selectinload(LectureVideoQuestionOption.post_narration)
                .selectinload(LectureVideoNarration.stored_object)
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_ids_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> AsyncGenerator[int, None]:
        stmt = select(LectureVideo.id).where(LectureVideo.class_id == int(class_id))
        result = await session.execute(stmt)
        for row in result:
            yield row.id

    @classmethod
    async def clear_normalized_content_rows(
        cls, session: AsyncSession, lecture_video_id: int
    ) -> None:
        intro_narration_ids = list(
            (
                await session.scalars(
                    select(LectureVideoQuestion.intro_narration_id).where(
                        LectureVideoQuestion.lecture_video_id == lecture_video_id,
                        LectureVideoQuestion.intro_narration_id.is_not(None),
                    )
                )
            ).all()
        )
        post_narration_ids = list(
            (
                await session.scalars(
                    select(LectureVideoQuestionOption.post_narration_id)
                    .join(
                        LectureVideoQuestion,
                        LectureVideoQuestion.id
                        == LectureVideoQuestionOption.question_id,
                    )
                    .where(
                        LectureVideoQuestion.lecture_video_id == lecture_video_id,
                        LectureVideoQuestionOption.post_narration_id.is_not(None),
                    )
                )
            ).all()
        )
        question_ids = select(LectureVideoQuestion.id).where(
            LectureVideoQuestion.lecture_video_id == lecture_video_id
        )
        narration_ids = [*intro_narration_ids, *post_narration_ids]
        await session.execute(
            delete(
                lecture_video_question_single_select_correct_option_association
            ).where(
                lecture_video_question_single_select_correct_option_association.c.question_id.in_(
                    question_ids
                )
            )
        )
        await session.execute(
            delete(LectureVideoQuestionOption).where(
                LectureVideoQuestionOption.question_id.in_(question_ids)
            )
        )
        await session.execute(
            delete(LectureVideoQuestion).where(
                LectureVideoQuestion.lecture_video_id == lecture_video_id
            )
        )
        if narration_ids:
            await session.execute(
                delete(LectureVideoNarration).where(
                    LectureVideoNarration.id.in_(narration_ids)
                )
            )

    @classmethod
    async def clone_for_class(
        cls, session: AsyncSession, lecture_video: "LectureVideo", target_class_id: int
    ) -> "LectureVideo":
        new_lecture_video = await LectureVideo.create(
            session,
            class_id=target_class_id,
            stored_object_id=lecture_video.stored_object_id,
            user_id=lecture_video.uploader_id,
            display_name=lecture_video.display_name,
            # Cross-class lecture video copies are only allowed when the source and
            # target classes share the same AI provider and additional provider
            # credentials, including ElevenLabs.
            voice_id=lecture_video.voice_id,
            manifest_data=lecture_video.manifest_data,
            transcript_data=lecture_video.transcript_data,
            generation_prompt=lecture_video.generation_prompt,
            video_description_duration_ms=lecture_video.video_description_duration_ms,
            manual_manifest=lecture_video.manual_manifest,
            manifest_version=lecture_video.manifest_version,
            lecture_video_chat_available=lecture_video.lecture_video_chat_available,
            source_lecture_video_id_snapshot=lecture_video.id,
            status=lecture_video.status,
            error_message=lecture_video.error_message,
            poster_stored_object_id=lecture_video.poster_stored_object_id,
            caption_stored_object_id=lecture_video.caption_stored_object_id,
        )

        option_map: dict[int, LectureVideoQuestionOption] = {}

        for question in sorted(lecture_video.questions, key=lambda item: item.position):
            intro_narration = None
            if question.intro_narration:
                intro_narration = LectureVideoNarration(
                    stored_object_id=question.intro_narration.stored_object_id,
                    status=question.intro_narration.status,
                    error_message=question.intro_narration.error_message,
                    tts_text=question.intro_narration.tts_text,
                )
                session.add(intro_narration)
                await session.flush()

            new_question = LectureVideoQuestion(
                lecture_video_id=new_lecture_video.id,
                position=question.position,
                question_type=question.question_type,
                passing_criteria=question.passing_criteria,
                allow_skip=question.allow_skip,
                question_text=question.question_text,
                intro_text=question.intro_text,
                stop_offset_ms=question.stop_offset_ms,
                intro_narration_id=intro_narration.id if intro_narration else None,
            )
            session.add(new_question)
            await session.flush()

            for option in sorted(question.options, key=lambda item: item.position):
                post_narration = None
                if option.post_narration:
                    post_narration = LectureVideoNarration(
                        stored_object_id=option.post_narration.stored_object_id,
                        status=option.post_narration.status,
                        error_message=option.post_narration.error_message,
                        tts_text=option.post_narration.tts_text,
                    )
                    session.add(post_narration)
                    await session.flush()

                new_option = LectureVideoQuestionOption(
                    question_id=new_question.id,
                    position=option.position,
                    option_text=option.option_text,
                    post_answer_text=option.post_answer_text,
                    continue_offset_ms=option.continue_offset_ms,
                    post_narration_id=post_narration.id if post_narration else None,
                )
                session.add(new_option)
                await session.flush()
                option_map[option.id] = new_option

            if question.correct_option is not None:
                await session.execute(
                    lecture_video_question_single_select_correct_option_association.insert().values(
                        question_id=new_question.id,
                        option_id=option_map[question.correct_option.id].id,
                    )
                )

        await session.flush()
        await session.refresh(new_lecture_video)
        return new_lecture_video


class LectureVideoProcessingRun(Base):
    __tablename__ = "lecture_video_processing_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_video_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_videos.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    lecture_video: Mapped[Optional["LectureVideo"]] = relationship(
        "LectureVideo", back_populates="processing_runs"
    )
    lecture_video_id_snapshot: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True
    )
    class_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    assistant_id_at_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage: Mapped[schemas.LectureVideoProcessingStage] = mapped_column(
        SQLEnum(schemas.LectureVideoProcessingStage),
        nullable=False,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[schemas.LectureVideoProcessingRunStatus] = mapped_column(
        SQLEnum(schemas.LectureVideoProcessingRunStatus),
        nullable=False,
        server_default=schemas.LectureVideoProcessingRunStatus.QUEUED.name,
    )
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    cancel_reason: Mapped[schemas.LectureVideoProcessingCancelReason | None] = (
        mapped_column(
            SQLEnum(schemas.LectureVideoProcessingCancelReason),
            nullable=True,
        )
    )
    lease_token: Mapped[str | None] = mapped_column(String, nullable=True)
    leased_by: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "lecture_video_processing_runs_active_stage_idx",
            "lecture_video_id_snapshot",
            "stage",
            unique=True,
            sqlite_where=text("status IN ('QUEUED', 'RUNNING')"),
            postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
        Index(
            "lecture_video_processing_runs_status_stage_lease_idx",
            "status",
            "stage",
            "lease_expires_at",
        ),
        Index(
            "lecture_video_processing_runs_snapshot_stage_attempt_idx",
            "lecture_video_id_snapshot",
            "stage",
            "attempt_number",
            unique=True,
        ),
    )

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        lecture_video_id: int | None,
        lecture_video_id_snapshot: int,
        class_id: int,
        assistant_id_at_start: int | None,
        stage: schemas.LectureVideoProcessingStage,
        attempt_number: int,
        status: schemas.LectureVideoProcessingRunStatus = (
            schemas.LectureVideoProcessingRunStatus.QUEUED
        ),
    ) -> "LectureVideoProcessingRun":
        run = LectureVideoProcessingRun(
            lecture_video_id=lecture_video_id,
            lecture_video_id_snapshot=lecture_video_id_snapshot,
            class_id=class_id,
            assistant_id_at_start=assistant_id_at_start,
            stage=stage,
            attempt_number=attempt_number,
            status=status,
        )
        session.add(run)
        await session.flush()
        await session.refresh(run)
        return run

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LectureVideoProcessingRun | None":
        stmt = select(LectureVideoProcessingRun).where(
            LectureVideoProcessingRun.id == int(id_)
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_latest_attempt_number(
        cls,
        session: AsyncSession,
        lecture_video_id_snapshot: int,
        stage: schemas.LectureVideoProcessingStage,
    ) -> int:
        stmt = select(func.max(LectureVideoProcessingRun.attempt_number)).where(
            LectureVideoProcessingRun.lecture_video_id_snapshot
            == lecture_video_id_snapshot,
            LectureVideoProcessingRun.stage == stage,
        )
        value = await session.scalar(stmt)
        return int(value or 0)

    @classmethod
    async def get_non_terminal_by_snapshot_stage(
        cls,
        session: AsyncSession,
        lecture_video_id_snapshot: int,
        stage: schemas.LectureVideoProcessingStage,
    ) -> "LectureVideoProcessingRun | None":
        stmt = (
            select(LectureVideoProcessingRun)
            .where(
                LectureVideoProcessingRun.lecture_video_id_snapshot
                == lecture_video_id_snapshot,
                LectureVideoProcessingRun.stage == stage,
                LectureVideoProcessingRun.status.in_(
                    [
                        schemas.LectureVideoProcessingRunStatus.QUEUED,
                        schemas.LectureVideoProcessingRunStatus.RUNNING,
                    ]
                ),
            )
            .order_by(LectureVideoProcessingRun.created.asc())
        )
        return (await session.scalars(stmt)).one_or_none()

    @classmethod
    async def cancel_active_by_lecture_video_id_snapshot(
        cls,
        session: AsyncSession,
        lecture_video_id_snapshot: int,
        *,
        cancel_reason: schemas.LectureVideoProcessingCancelReason,
        stages: Sequence[schemas.LectureVideoProcessingStage],
    ) -> bool:
        result = await session.execute(
            update(LectureVideoProcessingRun)
            .where(
                LectureVideoProcessingRun.lecture_video_id_snapshot
                == lecture_video_id_snapshot,
                LectureVideoProcessingRun.stage.in_(stages),
                LectureVideoProcessingRun.status.in_(
                    (
                        schemas.LectureVideoProcessingRunStatus.QUEUED,
                        schemas.LectureVideoProcessingRunStatus.RUNNING,
                    )
                ),
            )
            .values(
                status=schemas.LectureVideoProcessingRunStatus.CANCELLED,
                cancel_reason=cancel_reason,
                finished_at=func.now(),
                lease_token=None,
                leased_by=None,
                lease_expires_at=None,
            )
        )
        await session.flush()
        return bool(result.rowcount)


class LectureVideoQuestion(Base):
    __tablename__ = "lecture_video_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_video_id = Column(
        Integer, ForeignKey("lecture_videos.id", ondelete="CASCADE"), nullable=False
    )
    position = Column(Integer, nullable=False)
    question_type = Column(SQLEnum(schemas.LectureVideoQuestionType), nullable=False)
    passing_criteria = Column(String, nullable=True)
    allow_skip = Column(Boolean, nullable=False, server_default=false())
    question_text = Column(String, nullable=False)
    intro_text = Column(String, nullable=False)
    stop_offset_ms = Column(Integer, nullable=False)
    intro_narration_id = Column(
        Integer,
        ForeignKey(
            "lecture_video_narrations.id",
            ondelete="SET NULL",
            name="fk_lv_questions_intro_narration_id",
        ),
        nullable=True,
        unique=True,
    )
    lecture_video = relationship("LectureVideo", back_populates="questions")
    options = relationship(
        "LectureVideoQuestionOption",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="LectureVideoQuestionOption.position",
    )
    correct_option = relationship(
        "LectureVideoQuestionOption",
        secondary=lecture_video_question_single_select_correct_option_association,
        uselist=False,
    )
    intro_narration = relationship(
        "LectureVideoNarration",
        foreign_keys=[intro_narration_id],
        uselist=False,
    )

    __table_args__ = (
        Index(
            "lecture_video_question_position_idx",
            "lecture_video_id",
            "position",
            unique=True,
        ),
    )


class LectureVideoQuestionOption(Base):
    __tablename__ = "lecture_video_question_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id = Column(
        Integer,
        ForeignKey("lecture_video_questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    position = Column(Integer, nullable=False)
    option_text = Column(String, nullable=False)
    post_answer_text = Column(String, nullable=False)
    continue_offset_ms = Column(Integer, nullable=False)
    post_narration_id = Column(
        Integer,
        ForeignKey(
            "lecture_video_narrations.id",
            ondelete="SET NULL",
            name="fk_lv_question_options_post_narration_id",
        ),
        nullable=True,
        unique=True,
    )
    question = relationship("LectureVideoQuestion", back_populates="options")
    post_narration = relationship(
        "LectureVideoNarration",
        foreign_keys=[post_narration_id],
        uselist=False,
    )

    __table_args__ = (
        Index(
            "lecture_video_question_option_position_idx",
            "question_id",
            "position",
            unique=True,
        ),
        UniqueConstraint("question_id", "id"),
    )


class LectureVideoNarration(Base):
    __tablename__ = "lecture_video_narrations"

    id: Mapped[int] = mapped_column(primary_key=True)
    stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_video_narration_stored_objects.id",
            name="fk_lv_narrations_stored_object_id",
        ),
        nullable=True,
        index=True,
    )
    stored_object = relationship(
        "LectureVideoNarrationStoredObject",
        back_populates="narrations",
        uselist=False,
    )
    status = Column(
        SQLEnum(schemas.LectureVideoNarrationStatus),
        nullable=False,
        server_default=schemas.LectureVideoNarrationStatus.PENDING.name,
    )
    error_message = Column(String, nullable=True)
    tts_text = Column(Text, nullable=True)

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LectureVideoNarration | None":
        stmt = (
            select(LectureVideoNarration)
            .where(LectureVideoNarration.id == int(id_))
            .options(selectinload(LectureVideoNarration.stored_object))
        )
        return await session.scalar(stmt)


# Single-select correctness gets its own storage so multi-select can use a
# separate schema later without overloading the same table.
lecture_slide_question_single_select_correct_option_association = Table(
    "lecture_slide_question_single_select_correct_options",
    Base.metadata,
    Column(
        "question_id",
        Integer,
        ForeignKey("lecture_slide_questions.id", ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("option_id", Integer, nullable=False),
    ForeignKeyConstraint(
        ["question_id", "option_id"],
        [
            "lecture_slide_question_options.question_id",
            "lecture_slide_question_options.id",
        ],
        ondelete="CASCADE",
    ),
)


class LectureSlideSourceStoredObject(Base):
    __tablename__ = "lecture_slide_source_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    original_filename = Column(String, nullable=False)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    openai_file_object_id = Column(
        Integer,
        ForeignKey(
            "files.id",
            name="fk_ls_source_openai_file_object_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    openai_file = relationship(
        "File", back_populates="lecture_slide_input_sources", uselist=False
    )
    lecture_slide_decks = relationship(
        "LectureSlideDeck", back_populates="source_stored_object"
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        key: str,
        original_filename: str,
        content_type: str,
        content_length: int,
    ) -> "LectureSlideSourceStoredObject":
        stored_object = LectureSlideSourceStoredObject(
            key=key,
            original_filename=original_filename,
            content_type=content_type,
            content_length=content_length,
        )
        session.add(stored_object)
        await session.flush()
        await session.refresh(stored_object)
        return stored_object


class LectureSlideAdditionalContextFile(Base):
    __tablename__ = "lecture_slide_additional_context_files"
    __table_args__ = (
        UniqueConstraint(
            "lecture_slide_deck_id",
            "file_object_id",
            name="uq_ls_additional_context_deck_file_object",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_slide_deck_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_decks.id",
            name="fk_ls_additional_context_deck_id",
            ondelete="CASCADE",
        ),
        nullable=True,
        index=True,
    )
    lecture_slide_deck = relationship(
        "LectureSlideDeck", back_populates="additional_context_files"
    )
    file_object_id = Column(
        Integer,
        ForeignKey(
            "files.id",
            name="fk_ls_additional_context_file_object_id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    file = relationship(
        "File",
        back_populates="lecture_slide_additional_context_files",
        uselist=False,
    )
    class_id = Column(Integer, ForeignKey("classes.id"), nullable=False, index=True)
    uploader_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    position = Column(Integer, nullable=False, server_default="0")
    original_filename = Column(String, nullable=False)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    file_kind = Column(
        String,
        nullable=False,
        server_default=schemas.LECTURE_SLIDE_CONTEXT_FILE_KIND_OTHER,
    )
    usage_mode = Column(
        String,
        nullable=False,
        server_default=schemas.LECTURE_SLIDE_CONTEXT_FILE_USAGE_GUIDE,
    )
    usage_note = Column(Text, nullable=True)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        lecture_slide_deck_id: int | None,
        file_object_id: int,
        class_id: int,
        uploader_id: int | None,
        position: int,
        original_filename: str,
        content_type: str,
        content_length: int,
        file_kind: str = schemas.LECTURE_SLIDE_CONTEXT_FILE_KIND_OTHER,
        usage_mode: str = schemas.LECTURE_SLIDE_CONTEXT_FILE_USAGE_GUIDE,
        usage_note: str | None = None,
    ) -> "LectureSlideAdditionalContextFile":
        context_file = LectureSlideAdditionalContextFile(
            lecture_slide_deck_id=lecture_slide_deck_id,
            file_object_id=file_object_id,
            class_id=class_id,
            uploader_id=uploader_id,
            position=position,
            original_filename=original_filename,
            content_type=content_type,
            content_length=content_length,
            file_kind=file_kind,
            usage_mode=usage_mode,
            usage_note=usage_note,
        )
        session.add(context_file)
        await session.flush()
        await session.refresh(context_file)
        return context_file

    @classmethod
    async def get_all_by_ids_with_file(
        cls, session: AsyncSession, ids: Sequence[int], *, for_update: bool = False
    ) -> list["LectureSlideAdditionalContextFile"]:
        ids = [int(id_) for id_ in ids]
        if not ids:
            return []
        stmt = (
            select(LectureSlideAdditionalContextFile)
            .where(LectureSlideAdditionalContextFile.id.in_(ids))
            .options(selectinload(LectureSlideAdditionalContextFile.file))
        )
        if for_update:
            stmt = stmt.with_for_update()
        context_files = list((await session.scalars(stmt)).all())
        context_file_by_id = {
            context_file.id: context_file for context_file in context_files
        }
        return [context_file_by_id[id_] for id_ in ids if id_ in context_file_by_id]

    @classmethod
    async def get_all_by_deck_id_with_file(
        cls,
        session: AsyncSession,
        lecture_slide_deck_id: int,
        *,
        for_update: bool = False,
    ) -> list["LectureSlideAdditionalContextFile"]:
        stmt = (
            select(LectureSlideAdditionalContextFile)
            .where(
                LectureSlideAdditionalContextFile.lecture_slide_deck_id
                == int(lecture_slide_deck_id)
            )
            .options(selectinload(LectureSlideAdditionalContextFile.file))
            .order_by(
                LectureSlideAdditionalContextFile.position.asc(),
                LectureSlideAdditionalContextFile.id.asc(),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list((await session.scalars(stmt)).all())

    @classmethod
    async def get_file_object_ids_by_deck_id(
        cls, session: AsyncSession, lecture_slide_deck_id: int
    ) -> list[int]:
        stmt = select(LectureSlideAdditionalContextFile.file_object_id).where(
            LectureSlideAdditionalContextFile.lecture_slide_deck_id
            == int(lecture_slide_deck_id)
        )
        return [int(file_object_id) for file_object_id in await session.scalars(stmt)]

    @classmethod
    async def delete(cls, session: AsyncSession, id_: int) -> None:
        stmt = delete(LectureSlideAdditionalContextFile).where(
            LectureSlideAdditionalContextFile.id == int(id_)
        )
        await session.execute(stmt)

    @classmethod
    async def delete_all_by_deck_id(
        cls, session: AsyncSession, lecture_slide_deck_id: int
    ) -> None:
        stmt = delete(LectureSlideAdditionalContextFile).where(
            LectureSlideAdditionalContextFile.lecture_slide_deck_id
            == int(lecture_slide_deck_id)
        )
        await session.execute(stmt)


class LectureSlideImageStoredObject(Base):
    __tablename__ = "lecture_slide_image_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    width_px = Column(Integer, nullable=False)
    height_px = Column(Integer, nullable=False)
    pages = relationship("LectureSlidePage", back_populates="image_stored_object")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())


class LectureSlideMediaStoredObject(Base):
    __tablename__ = "lecture_slide_media_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    class_id = Column(Integer, ForeignKey("classes.id"), nullable=False, index=True)
    uploader_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    key = Column(String, nullable=False, unique=True)
    original_filename = Column(String, nullable=False)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    content_kind: Mapped[schemas.LectureSlideContentKind] = mapped_column(
        SQLEnum(schemas.LectureSlideContentKind), nullable=False
    )
    has_audio = Column(Boolean, nullable=False, default=True, server_default=true())
    duration_ms = Column(Integer, nullable=True)
    width_px = Column(Integer, nullable=True)
    height_px = Column(Integer, nullable=True)
    pages = relationship("LectureSlidePage", back_populates="media_stored_object")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        class_id: int,
        uploader_id: int | None,
        key: str,
        original_filename: str,
        content_type: str,
        content_length: int,
        content_kind: schemas.LectureSlideContentKind,
        duration_ms: int | None,
        width_px: int | None,
        height_px: int | None,
        has_audio: bool = True,
    ) -> "LectureSlideMediaStoredObject":
        media = cls(
            class_id=class_id,
            uploader_id=uploader_id,
            key=key,
            original_filename=original_filename,
            content_type=content_type,
            content_length=content_length,
            content_kind=content_kind,
            duration_ms=duration_ms,
            width_px=width_px,
            height_px=height_px,
            has_audio=has_audio,
        )
        session.add(media)
        await session.flush()
        await session.refresh(media)
        return media

    @classmethod
    async def get_all_by_ids(
        cls, session: AsyncSession, ids: Sequence[int], *, for_update: bool = False
    ) -> list["LectureSlideMediaStoredObject"]:
        normalized_ids = list(dict.fromkeys(int(id_) for id_ in ids))
        if not normalized_ids:
            return []
        stmt = select(cls).where(cls.id.in_(normalized_ids))
        if for_update:
            stmt = stmt.with_for_update()
        rows = list((await session.scalars(stmt)).all())
        rows_by_id = {row.id: row for row in rows}
        return [rows_by_id[id_] for id_ in normalized_ids if id_ in rows_by_id]

    @classmethod
    async def get_unreferenced_by_ids(
        cls, session: AsyncSession, ids: Sequence[int]
    ) -> list["LectureSlideMediaStoredObject"]:
        normalized_ids = list(dict.fromkeys(int(id_) for id_ in ids))
        if not normalized_ids:
            return []
        candidates = await cls.get_all_by_ids(session, normalized_ids, for_update=True)
        candidate_ids = [media.id for media in candidates]
        referenced_ids = set(
            await session.scalars(
                select(LectureSlidePage.media_stored_object_id).where(
                    LectureSlidePage.media_stored_object_id.in_(candidate_ids)
                )
            )
        )
        return [media for media in candidates if media.id not in referenced_ids]


class LectureSlideNarrationStoredObject(Base):
    __tablename__ = "lecture_slide_narration_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    duration_ms = Column(Integer, nullable=True)
    narrations = relationship("LectureSlideNarration", back_populates="stored_object")
    continuous_narration_decks = relationship(
        "LectureSlideDeck", back_populates="continuous_narration_stored_object"
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())


class LectureSlideCaptionStoredObject(Base):
    __tablename__ = "lecture_slide_caption_stored_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=False)
    content_length = Column(Integer, nullable=False, server_default="0")
    lecture_slide_decks = relationship(
        "LectureSlideDeck", back_populates="caption_stored_object"
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())


class LectureSlideNarration(Base):
    __tablename__ = "lecture_slide_narrations"

    id: Mapped[int] = mapped_column(primary_key=True)
    stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_narration_stored_objects.id",
            name="fk_ls_narrations_stored_object_id",
        ),
        nullable=True,
        index=True,
    )
    stored_object = relationship(
        "LectureSlideNarrationStoredObject",
        back_populates="narrations",
        uselist=False,
    )
    status: Mapped[schemas.LectureSlideNarrationStatus] = mapped_column(
        SQLEnum(schemas.LectureSlideNarrationStatus),
        nullable=False,
        server_default=schemas.LectureSlideNarrationStatus.PENDING.name,
    )
    error_message = Column(String, nullable=True)
    tts_text = Column(Text, nullable=True)

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LectureSlideNarration | None":
        stmt = (
            select(LectureSlideNarration)
            .where(LectureSlideNarration.id == int(id_))
            .options(selectinload(LectureSlideNarration.stored_object))
        )
        return await session.scalar(stmt)


class LectureSlideDeck(Base):
    __tablename__ = "lecture_slide_decks"

    id: Mapped[int] = mapped_column(primary_key=True)
    class_id = Column(Integer, ForeignKey("classes.id"), nullable=False, index=True)
    class_ = relationship("Class", back_populates="lecture_slide_decks")
    source_stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_source_stored_objects.id",
            name="fk_ls_decks_source_stored_object_id",
        ),
        nullable=False,
        index=True,
    )
    source_stored_object = relationship(
        "LectureSlideSourceStoredObject",
        back_populates="lecture_slide_decks",
        uselist=False,
    )
    continuous_narration_stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_narration_stored_objects.id",
            name="fk_ls_decks_continuous_narration_stored_object_id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    continuous_narration_stored_object = relationship(
        "LectureSlideNarrationStoredObject",
        back_populates="continuous_narration_decks",
        uselist=False,
    )
    caption_stored_object_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_caption_stored_objects.id",
            name="fk_ls_decks_caption_stored_object_id",
        ),
        nullable=True,
        index=True,
    )
    caption_stored_object = relationship(
        "LectureSlideCaptionStoredObject",
        back_populates="lecture_slide_decks",
        uselist=False,
    )
    assistants = relationship("Assistant", back_populates="lecture_slide_deck")
    threads = relationship("Thread", back_populates="lecture_slide_deck")
    processing_runs = relationship(
        "LectureSlideProcessingRun",
        back_populates="lecture_slide_deck",
    )
    translations = relationship(
        "LectureSlideTranslation",
        back_populates="lecture_slide_deck",
        cascade="all, delete-orphan",
    )
    pages = relationship(
        "LectureSlidePage",
        back_populates="lecture_slide_deck",
        cascade="all, delete-orphan",
        order_by="LectureSlidePage.position",
    )
    questions = relationship(
        "LectureSlideQuestion",
        back_populates="lecture_slide_deck",
        cascade="all, delete-orphan",
        order_by="LectureSlideQuestion.position",
    )
    additional_context_files = relationship(
        "LectureSlideAdditionalContextFile",
        back_populates="lecture_slide_deck",
        cascade="all, delete-orphan",
        order_by="LectureSlideAdditionalContextFile.position",
    )
    display_name = Column(String, nullable=False)
    voice_id = Column(String, nullable=True)
    generation_prompt: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))
    narration_prompt: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))
    transcript_data: Mapped[dict[str, Any] | None] = deferred(
        mapped_column(JSON, nullable=True)
    )
    context_data: Mapped[dict[str, Any] | None] = deferred(
        mapped_column(JSON, nullable=True)
    )
    context_version = Column(Integer, nullable=True)
    lecture_slide_chat_available: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    status: Mapped[schemas.LectureSlideDeckStatus] = mapped_column(
        SQLEnum(schemas.LectureSlideDeckStatus),
        nullable=False,
        server_default=schemas.LectureSlideDeckStatus.UPLOADED.name,
    )
    error_message = Column(String, nullable=True)
    uploader_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    source_lecture_slide_deck_id_snapshot = Column(Integer, nullable=True)
    slide_count = Column(Integer, nullable=False)
    source_page_count = Column(Integer, nullable=False, server_default="0")
    total_duration_ms = Column(Integer, nullable=True)
    continuous_narration_fingerprint = Column(String, nullable=True)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        class_id: int,
        source_stored_object_id: int,
        uploader_id: int | None,
        display_name: str,
        slide_count: int,
        source_page_count: int | None = None,
        voice_id: str | None = None,
        generation_prompt: str | None = None,
        narration_prompt: str | None = None,
        transcript_data: dict[str, Any] | None = None,
        context_data: dict[str, Any] | None = None,
        context_version: int | None = None,
        lecture_slide_chat_available: bool = False,
        status: schemas.LectureSlideDeckStatus = schemas.LectureSlideDeckStatus.UPLOADED,
        error_message: str | None = None,
        source_lecture_slide_deck_id_snapshot: int | None = None,
        total_duration_ms: int | None = None,
        continuous_narration_stored_object_id: int | None = None,
        caption_stored_object_id: int | None = None,
    ) -> "LectureSlideDeck":
        deck = LectureSlideDeck(
            class_id=class_id,
            source_stored_object_id=source_stored_object_id,
            uploader_id=uploader_id,
            display_name=display_name,
            voice_id=voice_id,
            generation_prompt=generation_prompt,
            narration_prompt=narration_prompt,
            transcript_data=transcript_data,
            context_data=context_data,
            context_version=context_version,
            lecture_slide_chat_available=lecture_slide_chat_available,
            status=status,
            error_message=error_message,
            source_lecture_slide_deck_id_snapshot=source_lecture_slide_deck_id_snapshot,
            slide_count=slide_count,
            source_page_count=source_page_count
            if source_page_count is not None
            else slide_count,
            total_duration_ms=total_duration_ms,
            continuous_narration_stored_object_id=continuous_narration_stored_object_id,
            caption_stored_object_id=caption_stored_object_id,
        )
        session.add(deck)
        await session.flush()
        await session.refresh(deck)
        await session.refresh(
            deck,
            attribute_names=[
                "generation_prompt",
                "narration_prompt",
                "transcript_data",
                "context_data",
            ],
        )
        return deck

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureSlideDeck"]:
        stmt = (
            select(LectureSlideDeck)
            .where(LectureSlideDeck.id == int(id_))
            .options(undefer(LectureSlideDeck.generation_prompt))
            .options(undefer(LectureSlideDeck.narration_prompt))
            .options(undefer(LectureSlideDeck.context_data))
            .options(selectinload(LectureSlideDeck.source_stored_object))
            .options(
                selectinload(LectureSlideDeck.additional_context_files).selectinload(
                    LectureSlideAdditionalContextFile.file
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_summary(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureSlideDeck"]:
        stmt = (
            select(LectureSlideDeck)
            .where(LectureSlideDeck.id == int(id_))
            .options(selectinload(LectureSlideDeck.source_stored_object))
            .options(
                selectinload(LectureSlideDeck.additional_context_files).selectinload(
                    LectureSlideAdditionalContextFile.file
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class(
        cls, session: AsyncSession, id_: int, class_id: int
    ) -> Optional["LectureSlideDeck"]:
        stmt = (
            select(LectureSlideDeck)
            .where(
                LectureSlideDeck.id == int(id_),
                LectureSlideDeck.class_id == int(class_id),
            )
            .options(undefer(LectureSlideDeck.generation_prompt))
            .options(undefer(LectureSlideDeck.narration_prompt))
            .options(undefer(LectureSlideDeck.transcript_data))
            .options(undefer(LectureSlideDeck.context_data))
            .options(selectinload(LectureSlideDeck.source_stored_object))
            .options(selectinload(LectureSlideDeck.pages))
            .options(
                selectinload(LectureSlideDeck.additional_context_files).selectinload(
                    LectureSlideAdditionalContextFile.file
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_processing_context(
        cls, session: AsyncSession, id_: int
    ) -> Optional["LectureSlideDeck"]:
        stmt = (
            select(LectureSlideDeck)
            .where(LectureSlideDeck.id == int(id_))
            .options(undefer(LectureSlideDeck.generation_prompt))
            .options(undefer(LectureSlideDeck.narration_prompt))
            .options(undefer(LectureSlideDeck.transcript_data))
            .options(undefer(LectureSlideDeck.context_data))
            .options(selectinload(LectureSlideDeck.source_stored_object))
            .options(
                selectinload(LectureSlideDeck.additional_context_files).selectinload(
                    LectureSlideAdditionalContextFile.file
                )
            )
            .options(selectinload(LectureSlideDeck.continuous_narration_stored_object))
            .options(selectinload(LectureSlideDeck.caption_stored_object))
            .options(
                selectinload(LectureSlideDeck.pages).selectinload(
                    LectureSlidePage.image_stored_object
                )
            )
            .options(
                selectinload(LectureSlideDeck.pages).selectinload(
                    LectureSlidePage.media_stored_object
                )
            )
            .options(
                selectinload(LectureSlideDeck.pages)
                .selectinload(LectureSlidePage.narration)
                .selectinload(LectureSlideNarration.stored_object)
            )
            .options(
                selectinload(LectureSlideDeck.questions).selectinload(
                    LectureSlideQuestion.options
                )
            )
            .options(
                selectinload(LectureSlideDeck.questions).selectinload(
                    LectureSlideQuestion.correct_option
                )
            )
            .options(
                selectinload(LectureSlideDeck.questions)
                .selectinload(LectureSlideQuestion.intro_narration)
                .selectinload(LectureSlideNarration.stored_object)
            )
            .options(
                selectinload(LectureSlideDeck.questions)
                .selectinload(LectureSlideQuestion.options)
                .selectinload(LectureSlideQuestionOption.post_narration)
                .selectinload(LectureSlideNarration.stored_object)
            )
        )
        return await session.scalar(stmt)

    def compute_continuous_narration_fingerprint(self) -> str:
        parts: list[str] = []
        for page in sorted(self.pages, key=lambda item: item.position):
            if page.narration is None or page.narration.stored_object is None:
                continue
            stored_object = page.narration.stored_object
            parts.append(
                f"{page.position}:{stored_object.id}:{stored_object.duration_ms}"
            )
        return "|".join(parts)

    def validated_composite_page_audio_objects(
        self,
    ) -> list["LectureSlideNarrationStoredObject"]:
        expected_start_ms = 0
        stored_objects: list["LectureSlideNarrationStoredObject"] = []
        invalid_pages: list[str] = []

        for page in sorted(self.pages, key=lambda item: item.position):
            has_narration_text = bool((page.narration_text or "").strip())
            if not has_narration_text and page.narration is None:
                continue
            if (
                page.narration is None
                or page.narration.status != schemas.LectureSlideNarrationStatus.READY
                or page.narration.stored_object is None
            ):
                if has_narration_text:
                    invalid_pages.append(
                        f"position={page.position} missing ready narration"
                    )
                continue
            stored_object = page.narration.stored_object
            if stored_object.duration_ms is None:
                invalid_pages.append(f"position={page.position} missing audio duration")
                continue
            if page.start_offset_ms is None or page.end_offset_ms is None:
                invalid_pages.append(f"position={page.position} missing offsets")
                continue
            if page.start_offset_ms != expected_start_ms:
                invalid_pages.append(
                    "position="
                    f"{page.position} non-contiguous start={page.start_offset_ms} "
                    f"expected={expected_start_ms}"
                )
                continue
            expected_end_ms = expected_start_ms + stored_object.duration_ms
            if page.end_offset_ms != expected_end_ms:
                invalid_pages.append(
                    "position="
                    f"{page.position} end={page.end_offset_ms} expected={expected_end_ms}"
                )
                continue
            stored_objects.append(stored_object)
            expected_start_ms = expected_end_ms

        if self.total_duration_ms != expected_start_ms:
            invalid_pages.append(
                f"deck total_duration_ms={self.total_duration_ms} "
                f"expected={expected_start_ms}"
            )
        if invalid_pages:
            raise RuntimeError(
                "Lecture slide composite artifacts require a contiguous ready "
                f"narration timeline before stitching. deck_id={self.id}; "
                + "; ".join(invalid_pages)
            )
        return stored_objects


class LectureSlideTranslation(Base):
    __tablename__ = "lecture_slide_translations"

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_slide_deck_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_decks.id", ondelete="CASCADE"),
        nullable=False,
    )
    lecture_slide_deck: Mapped["LectureSlideDeck"] = relationship(
        "LectureSlideDeck", back_populates="translations"
    )
    language_code: Mapped[str] = mapped_column(String(16), nullable=False)
    language_name: Mapped[str] = mapped_column(String(128), nullable=False)
    openai_model: Mapped[str] = mapped_column(String, nullable=False)
    question_texts: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[schemas.LectureSlideTranslationStatus] = mapped_column(
        SQLEnum(schemas.LectureSlideTranslationStatus),
        nullable=False,
        server_default=schemas.LectureSlideTranslationStatus.QUEUED.name,
    )
    stage: Mapped[schemas.LectureSlideTranslationStage] = mapped_column(
        SQLEnum(schemas.LectureSlideTranslationStage),
        nullable=False,
        server_default=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT.name,
    )
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    total_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    continuous_narration_stored_object_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "lecture_slide_narration_stored_objects.id",
            ondelete="SET NULL",
            name="fk_ls_translations_continuous_narration",
        ),
        nullable=True,
    )
    continuous_narration_stored_object: Mapped[
        "LectureSlideNarrationStoredObject | None"
    ] = relationship(
        "LectureSlideNarrationStoredObject",
        foreign_keys=[continuous_narration_stored_object_id],
    )
    caption_stored_object_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "lecture_slide_caption_stored_objects.id",
            ondelete="SET NULL",
            name="fk_ls_translations_caption",
        ),
        nullable=True,
        index=True,
    )
    caption_stored_object: Mapped["LectureSlideCaptionStoredObject | None"] = (
        relationship("LectureSlideCaptionStoredObject")
    )
    pages: Mapped[list["LectureSlideTranslationPage"]] = relationship(
        "LectureSlideTranslationPage",
        back_populates="translation",
        cascade="all, delete-orphan",
        order_by="LectureSlideTranslationPage.position",
    )
    narrations: Mapped[list["LectureSlideTranslationNarration"]] = relationship(
        cascade="all, delete-orphan"
    )
    runs: Mapped[list["LectureSlideTranslationRun"]] = relationship(
        "LectureSlideTranslationRun",
        back_populates="translation",
    )
    threads: Mapped[list["Thread"]] = relationship(
        "Thread", back_populates="lecture_slide_translation"
    )
    created: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )
    __table_args__ = (
        Index(
            "ix_ls_translation_continuous_audio",
            "continuous_narration_stored_object_id",
        ),
        UniqueConstraint(
            "lecture_slide_deck_id",
            "language_code",
            name="uq_ls_translation_deck_language",
        ),
    )

    def has_complete_timeline_for_deck(
        self,
        deck: "LectureSlideDeck",
        *,
        require_ready: bool = True,
    ) -> bool:
        if (
            self.lecture_slide_deck_id != deck.id
            or (
                require_ready
                and self.status != schemas.LectureSlideTranslationStatus.READY
            )
            or self.continuous_narration_stored_object_id is None
            or self.caption_stored_object_id is None
            or self.total_duration_ms is None
        ):
            return False

        deck_positions = [
            page.position for page in sorted(deck.pages, key=lambda page: page.position)
        ]
        translated_pages = sorted(self.pages, key=lambda page: page.position)
        if [page.position for page in translated_pages] != deck_positions:
            return False

        expected_start_ms = 0
        for page in translated_pages:
            if (
                page.start_offset_ms != expected_start_ms
                or page.end_offset_ms is None
                or page.end_offset_ms < expected_start_ms
            ):
                return False
            expected_start_ms = page.end_offset_ms
        return self.total_duration_ms == expected_start_ms

    @classmethod
    async def list_by_deck(
        cls, session: AsyncSession, deck_id: int
    ) -> list["LectureSlideTranslation"]:
        result = await session.scalars(
            select(cls)
            .where(cls.lecture_slide_deck_id == int(deck_id))
            .options(selectinload(cls.pages), selectinload(cls.runs))
            .order_by(cls.language_name)
        )
        return list(result)

    @classmethod
    async def get_by_deck_and_language(
        cls,
        session: AsyncSession,
        deck_id: int,
        language_code: str,
        *,
        for_update: bool = False,
    ) -> "LectureSlideTranslation | None":
        stmt = (
            select(cls)
            .where(
                cls.lecture_slide_deck_id == int(deck_id),
                cls.language_code == language_code,
            )
            .options(
                selectinload(cls.pages),
                selectinload(cls.runs),
                selectinload(cls.narrations),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return await session.scalar(stmt)


class LectureSlideTranslationPage(Base):
    __tablename__ = "lecture_slide_translation_pages"

    id: Mapped[int] = mapped_column(primary_key=True)
    translation_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_translations.id", ondelete="CASCADE"),
        nullable=False,
    )
    translation: Mapped["LectureSlideTranslation"] = relationship(
        "LectureSlideTranslation", back_populates="pages"
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    narration_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    narration_tts_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    narration_stored_object_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "lecture_slide_narration_stored_objects.id",
            ondelete="SET NULL",
            name="fk_ls_translation_pages_narration",
        ),
        nullable=True,
    )
    narration_stored_object: Mapped["LectureSlideNarrationStoredObject | None"] = (
        relationship(
            "LectureSlideNarrationStoredObject",
            foreign_keys=[narration_stored_object_id],
        )
    )
    word_timings: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True
    )
    start_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "ix_ls_translation_page_audio",
            "narration_stored_object_id",
        ),
        UniqueConstraint(
            "translation_id",
            "position",
            name="uq_ls_translation_page_position",
        ),
    )


class LectureSlideTranslationNarration(Base):
    """Translated speech only; the source question and choices remain unchanged."""

    __tablename__ = "lecture_slide_translation_narrations"

    id: Mapped[int] = mapped_column(primary_key=True)
    translation_id: Mapped[int] = mapped_column(
        ForeignKey("lecture_slide_translations.id", ondelete="CASCADE"), index=True
    )
    source_narration_id: Mapped[int] = mapped_column(
        ForeignKey("lecture_slide_narrations.id", ondelete="CASCADE")
    )
    text: Mapped[str] = mapped_column(Text)
    tts_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    stored_object_id: Mapped[int | None] = mapped_column(
        ForeignKey("lecture_slide_narration_stored_objects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    __table_args__ = (UniqueConstraint("translation_id", "source_narration_id"),)


class LectureSlideTranslationRun(Base):
    __tablename__ = "lecture_slide_translation_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    translation_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_translations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    translation: Mapped["LectureSlideTranslation | None"] = relationship(
        "LectureSlideTranslation", back_populates="runs"
    )
    translation_id_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    stage: Mapped[schemas.LectureSlideTranslationStage] = mapped_column(
        SQLEnum(schemas.LectureSlideTranslationStage), nullable=False
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_parts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    total_parts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    status: Mapped[schemas.LectureSlideTranslationRunStatus] = mapped_column(
        SQLEnum(schemas.LectureSlideTranslationRunStatus),
        nullable=False,
        server_default=schemas.LectureSlideTranslationRunStatus.QUEUED.name,
    )
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String, nullable=True)
    leased_by: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "ix_ls_translation_run_snapshot",
            "translation_id_snapshot",
        ),
        Index(
            "lecture_slide_translation_runs_active_idx",
            "translation_id_snapshot",
            unique=True,
            sqlite_where=text("status IN ('QUEUED', 'RUNNING')"),
            postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
        UniqueConstraint(
            "translation_id_snapshot",
            "attempt_number",
            name="uq_ls_translation_run_attempt",
        ),
        Index(
            "lecture_slide_translation_runs_status_lease_idx",
            "status",
            "lease_expires_at",
        ),
    )

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LectureSlideTranslationRun | None":
        return await session.scalar(select(cls).where(cls.id == int(id_)))

    @classmethod
    async def get_non_terminal(
        cls, session: AsyncSession, translation_id: int
    ) -> "LectureSlideTranslationRun | None":
        return await session.scalar(
            select(cls)
            .where(
                cls.translation_id_snapshot == int(translation_id),
                cls.status.in_(
                    [
                        schemas.LectureSlideTranslationRunStatus.QUEUED,
                        schemas.LectureSlideTranslationRunStatus.RUNNING,
                    ]
                ),
            )
            .order_by(cls.created.asc())
        )

    @classmethod
    async def get_latest_attempt_number(
        cls, session: AsyncSession, translation_id: int
    ) -> int:
        value = await session.scalar(
            select(func.max(cls.attempt_number)).where(
                cls.translation_id_snapshot == int(translation_id)
            )
        )
        return int(value or 0)


_LECTURE_SLIDE_PROCESSING_STAGE_ORDER: Mapping[
    schemas.LectureSlideProcessingStage, int
] = {
    schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION: 0,
    schemas.LectureSlideProcessingStage.NARRATION_TEXT: 1,
    schemas.LectureSlideProcessingStage.NARRATION_AUDIO: 2,
    schemas.LectureSlideProcessingStage.NARRATION_TRANSCRIPTION: 3,
    schemas.LectureSlideProcessingStage.MANIFEST_GENERATION: 4,
    schemas.LectureSlideProcessingStage.COMPOSITE_ARTIFACTS: 5,
}


class LectureSlideProcessingRun(Base):
    __tablename__ = "lecture_slide_processing_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_slide_deck_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_decks.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    lecture_slide_deck: Mapped[Optional["LectureSlideDeck"]] = relationship(
        "LectureSlideDeck", back_populates="processing_runs"
    )
    lecture_slide_deck_id_snapshot: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True
    )
    class_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    assistant_id_at_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage: Mapped[schemas.LectureSlideProcessingStage] = mapped_column(
        SQLEnum(schemas.LectureSlideProcessingStage),
        nullable=False,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    force_manifest_generation: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # None regenerates all pages; a list scopes generation within this snapshot.
    narration_positions: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[schemas.LectureSlideProcessingRunStatus] = mapped_column(
        SQLEnum(schemas.LectureSlideProcessingRunStatus),
        nullable=False,
        server_default=schemas.LectureSlideProcessingRunStatus.QUEUED.name,
    )
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    cancel_reason: Mapped[schemas.LectureSlideProcessingCancelReason | None] = (
        mapped_column(
            SQLEnum(schemas.LectureSlideProcessingCancelReason),
            nullable=True,
        )
    )
    lease_token: Mapped[str | None] = mapped_column(String, nullable=True)
    leased_by: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "lecture_slide_processing_runs_active_idx",
            "lecture_slide_deck_id_snapshot",
            unique=True,
            sqlite_where=text("status IN ('QUEUED', 'RUNNING')"),
            postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
        Index(
            "lecture_slide_processing_runs_status_stage_lease_idx",
            "status",
            "stage",
            "lease_expires_at",
        ),
        Index(
            "lecture_slide_processing_runs_snapshot_attempt_idx",
            "lecture_slide_deck_id_snapshot",
            "attempt_number",
            unique=True,
        ),
    )

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        lecture_slide_deck_id: int | None,
        lecture_slide_deck_id_snapshot: int,
        class_id: int,
        assistant_id_at_start: int | None,
        stage: schemas.LectureSlideProcessingStage,
        attempt_number: int,
        status: schemas.LectureSlideProcessingRunStatus = (
            schemas.LectureSlideProcessingRunStatus.QUEUED
        ),
        force_manifest_generation: bool = False,
        narration_positions: list[int] | None = None,
    ) -> "LectureSlideProcessingRun":
        run = LectureSlideProcessingRun(
            lecture_slide_deck_id=lecture_slide_deck_id,
            lecture_slide_deck_id_snapshot=lecture_slide_deck_id_snapshot,
            class_id=class_id,
            assistant_id_at_start=assistant_id_at_start,
            stage=stage,
            attempt_number=attempt_number,
            status=status,
            force_manifest_generation=force_manifest_generation,
            narration_positions=narration_positions,
        )
        session.add(run)
        await session.flush()
        await session.refresh(run)
        return run

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LectureSlideProcessingRun | None":
        stmt = select(LectureSlideProcessingRun).where(
            LectureSlideProcessingRun.id == int(id_)
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_latest_attempt_number(
        cls,
        session: AsyncSession,
        lecture_slide_deck_id_snapshot: int,
    ) -> int:
        stmt = select(func.max(LectureSlideProcessingRun.attempt_number)).where(
            LectureSlideProcessingRun.lecture_slide_deck_id_snapshot
            == lecture_slide_deck_id_snapshot,
        )
        value = await session.scalar(stmt)
        return int(value or 0)

    @classmethod
    async def get_non_terminal_by_snapshot(
        cls,
        session: AsyncSession,
        lecture_slide_deck_id_snapshot: int,
    ) -> "LectureSlideProcessingRun | None":
        stmt = (
            select(LectureSlideProcessingRun)
            .where(
                LectureSlideProcessingRun.lecture_slide_deck_id_snapshot
                == lecture_slide_deck_id_snapshot,
                LectureSlideProcessingRun.status.in_(
                    [
                        schemas.LectureSlideProcessingRunStatus.QUEUED,
                        schemas.LectureSlideProcessingRunStatus.RUNNING,
                    ]
                ),
            )
            .order_by(LectureSlideProcessingRun.created.asc())
            .with_for_update()
        )
        return (await session.scalars(stmt)).one_or_none()

    def stage_precedes_current(
        self, requested_stage: schemas.LectureSlideProcessingStage
    ) -> bool:
        current_stage = schemas.LectureSlideProcessingStage(self.stage)
        return (
            _LECTURE_SLIDE_PROCESSING_STAGE_ORDER[requested_stage]
            < _LECTURE_SLIDE_PROCESSING_STAGE_ORDER[current_stage]
        )

    def mark_cancelled_for_rewind(self) -> None:
        """Cancel this in-flight run because a request needs an earlier stage; a fresh
        run will be created at the requested stage."""
        self.status = schemas.LectureSlideProcessingRunStatus.CANCELLED
        self.cancel_reason = (
            schemas.LectureSlideProcessingCancelReason.SUPERSEDED_BY_EARLIER_STAGE
        )
        self.finished_at = utcnow()
        self.lease_token = None
        self.leased_by = None
        self.lease_expires_at = None


class LectureSlidePage(Base):
    __tablename__ = "lecture_slide_pages"

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_slide_deck_id = Column(
        Integer,
        ForeignKey("lecture_slide_decks.id", ondelete="CASCADE"),
        nullable=False,
    )
    lecture_slide_deck = relationship("LectureSlideDeck", back_populates="pages")
    position = Column(Integer, nullable=False)
    content_kind: Mapped[schemas.LectureSlideContentKind] = mapped_column(
        SQLEnum(schemas.LectureSlideContentKind),
        nullable=False,
        server_default=schemas.LectureSlideContentKind.SLIDE.name,
    )
    video_muted = Column(Boolean, nullable=False, default=False, server_default=false())
    source_page_number = Column(Integer, nullable=True)
    image_stored_object_id = Column(
        Integer,
        ForeignKey("lecture_slide_image_stored_objects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    image_stored_object = relationship(
        "LectureSlideImageStoredObject",
        back_populates="pages",
        uselist=False,
    )
    media_stored_object_id = Column(
        Integer,
        ForeignKey("lecture_slide_media_stored_objects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    media_stored_object = relationship(
        "LectureSlideMediaStoredObject", back_populates="pages", uselist=False
    )
    title = Column(Text, nullable=True)
    extracted_text = Column(Text, nullable=True)
    user_notes = Column(Text, nullable=True)
    narration_text = Column(Text, nullable=True)
    narration_tts_text = Column(Text, nullable=True)
    image_description = Column(Text, nullable=True)
    narration_id = Column(
        Integer,
        ForeignKey("lecture_slide_narrations.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    narration = relationship(
        "LectureSlideNarration",
        foreign_keys=[narration_id],
        uselist=False,
    )
    start_offset_ms = Column(Integer, nullable=True)
    end_offset_ms = Column(Integer, nullable=True)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index(
            "lecture_slide_page_position_idx",
            "lecture_slide_deck_id",
            "position",
            unique=True,
        ),
    )


class LectureSlideQuestion(Base):
    __tablename__ = "lecture_slide_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_slide_deck_id = Column(
        Integer,
        ForeignKey("lecture_slide_decks.id", ondelete="CASCADE"),
        nullable=False,
    )
    lecture_slide_deck = relationship("LectureSlideDeck", back_populates="questions")
    position = Column(Integer, nullable=False)
    slide_position = Column(Integer, nullable=False)
    slide_offset_ms = Column(Integer, nullable=True)
    stop_offset_ms = Column(Integer, nullable=True)
    question_type = Column(SQLEnum(schemas.LectureSlideQuestionType), nullable=False)
    passing_criteria = Column(String, nullable=True)
    allow_skip = Column(Boolean, nullable=False, server_default=false())
    question_text = Column(String, nullable=False)
    intro_text = Column(String, nullable=False)
    intro_narration_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_narrations.id",
            ondelete="SET NULL",
            name="fk_ls_questions_intro_narration_id",
        ),
        nullable=True,
        unique=True,
    )
    correct_option = relationship(
        "LectureSlideQuestionOption",
        secondary=lecture_slide_question_single_select_correct_option_association,
        uselist=False,
    )
    options = relationship(
        "LectureSlideQuestionOption",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="LectureSlideQuestionOption.position",
    )
    intro_narration = relationship(
        "LectureSlideNarration",
        foreign_keys=[intro_narration_id],
        uselist=False,
    )

    __table_args__ = (
        Index(
            "lecture_slide_question_position_idx",
            "lecture_slide_deck_id",
            "position",
            unique=True,
        ),
    )

    @classmethod
    async def retime_for_deck(
        cls, session: AsyncSession, deck: "LectureSlideDeck"
    ) -> None:
        page_offsets = {
            page.position: (page.start_offset_ms, page.end_offset_ms)
            for page in deck.pages
        }
        questions = (
            await session.scalars(
                select(LectureSlideQuestion)
                .where(LectureSlideQuestion.lecture_slide_deck_id == deck.id)
                .options(selectinload(LectureSlideQuestion.options))
            )
        ).all()
        for question in questions:
            start_offset_ms, end_offset_ms = page_offsets.get(
                question.slide_position, (None, None)
            )
            if start_offset_ms is None or end_offset_ms is None:
                slide_offset_ms: int | None = None
                stop_offset_ms: int | None = None
            else:
                slide_offset_ms = end_offset_ms - start_offset_ms
                stop_offset_ms = end_offset_ms
            question.slide_offset_ms = slide_offset_ms
            question.stop_offset_ms = stop_offset_ms
            session.add(question)
            for option in question.options:
                option.continue_slide_position = question.slide_position
                option.continue_slide_offset_ms = slide_offset_ms
                option.continue_offset_ms = stop_offset_ms
                session.add(option)


class LectureSlideQuestionOption(Base):
    __tablename__ = "lecture_slide_question_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id = Column(
        Integer,
        ForeignKey("lecture_slide_questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    position = Column(Integer, nullable=False)
    option_text = Column(String, nullable=False)
    post_answer_text = Column(String, nullable=False)
    continue_slide_position = Column(Integer, nullable=True)
    continue_slide_offset_ms = Column(Integer, nullable=True)
    continue_offset_ms = Column(Integer, nullable=True)
    post_narration_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_narrations.id",
            ondelete="SET NULL",
            name="fk_ls_question_options_post_narration_id",
        ),
        nullable=True,
        unique=True,
    )
    question = relationship("LectureSlideQuestion", back_populates="options")
    post_narration = relationship(
        "LectureSlideNarration",
        foreign_keys=[post_narration_id],
        uselist=False,
    )

    __table_args__ = (
        Index(
            "lecture_slide_question_option_position_idx",
            "question_id",
            "position",
            unique=True,
        ),
        UniqueConstraint("question_id", "id"),
    )


class LectureSlideThreadState(Base):
    __tablename__ = "lecture_slide_thread_states"

    thread_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), primary_key=True
    )
    thread: Mapped["Thread"] = relationship(
        "Thread", back_populates="lecture_slide_state", uselist=False
    )
    state: Mapped[schemas.InteractiveLessonSessionState] = mapped_column(
        SQLEnum(schemas.InteractiveLessonSessionState),
        nullable=False,
        server_default=schemas.InteractiveLessonSessionState.PLAYING.name,
    )
    check_attempt_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    check_outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    current_question_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_questions.id", ondelete="SET NULL"),
        nullable=True,
    )
    active_option_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_question_options.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_known_offset_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    furthest_offset_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    last_chat_context_end_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    controller_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    controller_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True
    )
    controller_anonymous_session_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("anonymous_sessions.id", ondelete="SET NULL"), nullable=True
    )
    controller_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    current_question: Mapped["LectureSlideQuestion | None"] = relationship(
        "LectureSlideQuestion", foreign_keys=[current_question_id]
    )
    active_option: Mapped["LectureSlideQuestionOption | None"] = relationship(
        "LectureSlideQuestionOption", foreign_keys=[active_option_id]
    )
    controller_user: Mapped["User | None"] = relationship(
        "User", foreign_keys=[controller_user_id]
    )

    @property
    def normalized_controller_lease_expires_at(self) -> datetime | None:
        lease_expires_at = self.controller_lease_expires_at
        if lease_expires_at is not None and lease_expires_at.tzinfo is None:
            return lease_expires_at.replace(tzinfo=timezone.utc)
        return lease_expires_at

    @classmethod
    async def create(
        cls, session: AsyncSession, data: dict
    ) -> "LectureSlideThreadState":
        state = LectureSlideThreadState(**data)
        session.add(state)
        await session.flush()
        return state

    @classmethod
    async def get_by_thread_id_with_context(
        cls,
        session: AsyncSession,
        thread_id: int,
        *,
        for_update: bool = False,
    ) -> "LectureSlideThreadState | None":
        stmt = (
            select(LectureSlideThreadState)
            .where(LectureSlideThreadState.thread_id == thread_id)
            .options(
                selectinload(LectureSlideThreadState.thread).options(
                    *_thread_lecture_slide_base_loaders()
                ),
                selectinload(LectureSlideThreadState.current_question).options(
                    *_lecture_slide_question_context_loaders(
                        include_correct_option=False
                    )
                ),
                selectinload(LectureSlideThreadState.active_option).options(
                    _lecture_slide_post_narration_loader()
                ),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        state = await session.scalar(stmt)
        if state is not None:
            # Runtime writes rely on callers taking a row lock before they allocate the
            # next interaction event_index. Mark the loaded instance so downstream code
            # can assert that invariant close to the write path.
            state._locked_for_interaction_append = for_update
        return state


class LectureSlideInteraction(Base):
    __tablename__ = "lecture_slide_interactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    event_index: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True
    )
    event_type: Mapped[schemas.InteractiveLessonInteractionEventType] = mapped_column(
        SQLEnum(schemas.InteractiveLessonInteractionEventType), nullable=False
    )
    question_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_questions.id", ondelete="SET NULL"),
        nullable=True,
    )
    option_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_slide_question_options.id", ondelete="SET NULL"),
        nullable=True,
    )
    offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    from_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default=generate_lecture_slide_interaction_idempotency_key,
    )
    created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    thread: Mapped["Thread"] = relationship(
        "Thread", back_populates="lecture_slide_interactions"
    )
    actor: Mapped["User | None"] = relationship("User", foreign_keys=[actor_user_id])
    question: Mapped["LectureSlideQuestion | None"] = relationship(
        "LectureSlideQuestion", foreign_keys=[question_id]
    )
    option: Mapped["LectureSlideQuestionOption | None"] = relationship(
        "LectureSlideQuestionOption", foreign_keys=[option_id]
    )

    __table_args__ = (
        UniqueConstraint("thread_id", "event_index"),
        UniqueConstraint("thread_id", "idempotency_key"),
        Index("lecture_slide_interaction_thread_created_idx", "thread_id", "created"),
    )

    @classmethod
    async def create(
        cls, session: AsyncSession, data: dict
    ) -> "LectureSlideInteraction":
        payload = dict(data)
        idempotency_key = payload.get("idempotency_key")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            payload["idempotency_key"] = cls.generate_idempotency_key()
        interaction = LectureSlideInteraction(**payload)
        session.add(interaction)
        await session.flush()
        return interaction

    @staticmethod
    def generate_idempotency_key() -> str:
        return generate_lecture_slide_interaction_idempotency_key()

    @classmethod
    async def get_by_thread_and_idempotency_key(
        cls, session: AsyncSession, thread_id: int, idempotency_key: str
    ) -> "LectureSlideInteraction | None":
        stmt = select(LectureSlideInteraction).where(
            LectureSlideInteraction.thread_id == thread_id,
            LectureSlideInteraction.idempotency_key == idempotency_key,
        )
        return await session.scalar(stmt)

    @classmethod
    async def list_question_history_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> list["LectureSlideInteraction"]:
        stmt = (
            select(LectureSlideInteraction)
            .where(
                LectureSlideInteraction.thread_id == thread_id,
                LectureSlideInteraction.event_type.in_(
                    [
                        schemas.InteractiveLessonInteractionEventType.QUESTION_PRESENTED,
                        schemas.InteractiveLessonInteractionEventType.ANSWER_SUBMITTED,
                    ]
                ),
            )
            .options(
                selectinload(LectureSlideInteraction.question).options(
                    selectinload(LectureSlideQuestion.options),
                    selectinload(LectureSlideQuestion.correct_option),
                ),
                selectinload(LectureSlideInteraction.option),
                selectinload(LectureSlideInteraction.actor),
            )
            .order_by(asc(LectureSlideInteraction.event_index))
        )
        return list((await session.scalars(stmt)).all())

    @classmethod
    async def get_next_event_index(cls, session: AsyncSession, thread_id: int) -> int:
        return (
            await session.scalar(
                select(
                    func.coalesce(func.max(LectureSlideInteraction.event_index), 0)
                ).where(LectureSlideInteraction.thread_id == thread_id)
            )
        ) + 1

    @classmethod
    async def get_latest_created_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> datetime | None:
        stmt = (
            select(LectureSlideInteraction.created)
            .where(LectureSlideInteraction.thread_id == thread_id)
            .order_by(desc(LectureSlideInteraction.event_index))
            .limit(1)
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_answered_question_ids_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> set[int]:
        stmt = select(distinct(LectureSlideInteraction.question_id)).where(
            LectureSlideInteraction.thread_id == thread_id,
            LectureSlideInteraction.question_id.is_not(None),
            LectureSlideInteraction.event_type
            == schemas.InteractiveLessonInteractionEventType.ANSWER_SUBMITTED,
        )
        return {int(question_id) for question_id in await session.scalars(stmt)}


def _lecture_slide_post_narration_loader() -> Load:
    return selectinload(LectureSlideQuestionOption.post_narration).selectinload(
        LectureSlideNarration.stored_object
    )


def _lecture_slide_question_context_loaders(
    *, include_correct_option: bool = True
) -> tuple[Load, ...]:
    loaders: list[Load] = [
        selectinload(LectureSlideQuestion.options).options(
            _lecture_slide_post_narration_loader()
        ),
        selectinload(LectureSlideQuestion.intro_narration).selectinload(
            LectureSlideNarration.stored_object
        ),
    ]
    if include_correct_option:
        loaders.append(selectinload(LectureSlideQuestion.correct_option))
    return tuple(loaders)


def _thread_lecture_slide_base_loaders() -> tuple[Load, ...]:
    return (
        selectinload(Thread.users).load_only(
            User.id,
            User.created,
            User.anonymous_link_id,
            User.first_name,
            User.last_name,
            User.display_name,
            User.email,
        ),
        selectinload(Thread.assistant).load_only(
            Assistant.id,
            Assistant.name,
            Assistant.lecture_slide_deck_id,
            Assistant.allow_lesson_timeline_bypass,
        ),
        selectinload(Thread.lecture_slide_deck).options(
            undefer(LectureSlideDeck.transcript_data),
            undefer(LectureSlideDeck.context_data),
            selectinload(LectureSlideDeck.source_stored_object),
            selectinload(LectureSlideDeck.additional_context_files).selectinload(
                LectureSlideAdditionalContextFile.file
            ),
            selectinload(LectureSlideDeck.continuous_narration_stored_object),
            selectinload(LectureSlideDeck.caption_stored_object),
            selectinload(LectureSlideDeck.pages).selectinload(
                LectureSlidePage.image_stored_object
            ),
            selectinload(LectureSlideDeck.pages).selectinload(
                LectureSlidePage.media_stored_object
            ),
            selectinload(LectureSlideDeck.pages)
            .selectinload(LectureSlidePage.narration)
            .selectinload(LectureSlideNarration.stored_object),
            selectinload(LectureSlideDeck.questions).options(
                *_lecture_slide_question_context_loaders()
            ),
        ),
        selectinload(Thread.lecture_slide_translation).options(
            selectinload(LectureSlideTranslation.narrations),
            selectinload(LectureSlideTranslation.pages).selectinload(
                LectureSlideTranslationPage.narration_stored_object
            ),
            selectinload(LectureSlideTranslation.continuous_narration_stored_object),
            selectinload(LectureSlideTranslation.caption_stored_object),
        ),
    )


def _thread_lecture_slide_state_loader() -> Load:
    return selectinload(Thread.lecture_slide_state).options(
        selectinload(LectureSlideThreadState.current_question).options(
            *_lecture_slide_question_context_loaders(include_correct_option=False)
        ),
        selectinload(LectureSlideThreadState.active_option).options(
            _lecture_slide_post_narration_loader()
        ),
    )


def _thread_lecture_slide_context_loaders() -> tuple[Load, ...]:
    return (
        *_thread_lecture_slide_base_loaders(),
        _thread_lecture_slide_state_loader(),
    )


def _lecture_video_post_narration_loader() -> Load:
    return selectinload(LectureVideoQuestionOption.post_narration).selectinload(
        LectureVideoNarration.stored_object
    )


def _lecture_video_question_context_loaders(
    *, include_correct_option: bool = True
) -> tuple[Load, ...]:
    loaders: list[Load] = [
        selectinload(LectureVideoQuestion.options).options(
            _lecture_video_post_narration_loader()
        ),
        selectinload(LectureVideoQuestion.intro_narration).selectinload(
            LectureVideoNarration.stored_object
        ),
    ]
    if include_correct_option:
        loaders.append(selectinload(LectureVideoQuestion.correct_option))
    return tuple(loaders)


def _thread_lecture_video_base_loaders() -> tuple[Load, ...]:
    return (
        selectinload(Thread.users).load_only(
            User.id,
            User.created,
            User.anonymous_link_id,
            User.first_name,
            User.last_name,
            User.display_name,
            User.email,
        ),
        selectinload(Thread.assistant).load_only(
            Assistant.id,
            Assistant.name,
            Assistant.lecture_video_id,
            Assistant.allow_lesson_timeline_bypass,
        ),
        selectinload(Thread.lecture_video).options(
            undefer(LectureVideo.manifest_data),
            undefer(LectureVideo.transcript_data),
            selectinload(LectureVideo.stored_object),
            selectinload(LectureVideo.questions).options(
                *_lecture_video_question_context_loaders()
            ),
        ),
    )


def _thread_lecture_video_state_loader() -> Load:
    return selectinload(Thread.lecture_video_state).options(
        selectinload(LectureVideoThreadState.current_question).options(
            *_lecture_video_question_context_loaders(include_correct_option=False)
        ),
        selectinload(LectureVideoThreadState.active_option).options(
            _lecture_video_post_narration_loader()
        ),
    )


def _thread_lecture_video_context_loaders() -> tuple[Load, ...]:
    return (
        *_thread_lecture_video_base_loaders(),
        _thread_lecture_video_state_loader(),
    )


class LectureVideoThreadState(Base):
    __tablename__ = "lecture_video_thread_states"

    thread_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), primary_key=True
    )
    thread: Mapped["Thread"] = relationship(
        "Thread", back_populates="lecture_video_state", uselist=False
    )
    state: Mapped[schemas.LectureVideoSessionState] = mapped_column(
        SQLEnum(schemas.LectureVideoSessionState),
        nullable=False,
        server_default=schemas.LectureVideoSessionState.PLAYING.name,
    )
    check_attempt_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    check_outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    current_question_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_video_questions.id", ondelete="SET NULL"),
        nullable=True,
    )
    active_option_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_video_question_options.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_known_offset_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    furthest_offset_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    last_chat_context_end_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    controller_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    controller_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True
    )
    controller_anonymous_session_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("anonymous_sessions.id", ondelete="SET NULL"), nullable=True
    )
    controller_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    current_question: Mapped["LectureVideoQuestion | None"] = relationship(
        "LectureVideoQuestion", foreign_keys=[current_question_id]
    )
    active_option: Mapped["LectureVideoQuestionOption | None"] = relationship(
        "LectureVideoQuestionOption", foreign_keys=[active_option_id]
    )
    controller_user: Mapped["User | None"] = relationship(
        "User", foreign_keys=[controller_user_id]
    )

    @property
    def normalized_controller_lease_expires_at(self) -> datetime | None:
        lease_expires_at = self.controller_lease_expires_at
        if lease_expires_at is not None and lease_expires_at.tzinfo is None:
            return lease_expires_at.replace(tzinfo=timezone.utc)
        return lease_expires_at

    @classmethod
    async def create(
        cls, session: AsyncSession, data: dict
    ) -> "LectureVideoThreadState":
        state = LectureVideoThreadState(**data)
        session.add(state)
        await session.flush()
        return state

    @classmethod
    async def get_by_thread_id_with_context(
        cls,
        session: AsyncSession,
        thread_id: int,
        *,
        for_update: bool = False,
    ) -> "LectureVideoThreadState | None":
        stmt = (
            select(LectureVideoThreadState)
            .where(LectureVideoThreadState.thread_id == thread_id)
            .options(
                selectinload(LectureVideoThreadState.thread).options(
                    *_thread_lecture_video_base_loaders()
                ),
                selectinload(LectureVideoThreadState.current_question).options(
                    *_lecture_video_question_context_loaders(
                        include_correct_option=False
                    )
                ),
                selectinload(LectureVideoThreadState.active_option).options(
                    _lecture_video_post_narration_loader()
                ),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        state = await session.scalar(stmt)
        if state is not None:
            # Runtime writes rely on callers taking a row lock before they allocate the
            # next interaction event_index. Mark the loaded instance so downstream code
            # can assert that invariant close to the write path.
            state._locked_for_interaction_append = for_update
        return state


class LectureVideoInteraction(Base):
    __tablename__ = "lecture_video_interactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    event_index: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True
    )
    event_type: Mapped[schemas.LectureVideoInteractionEventType] = mapped_column(
        SQLEnum(schemas.LectureVideoInteractionEventType), nullable=False
    )
    question_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_video_questions.id", ondelete="SET NULL"),
        nullable=True,
    )
    option_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("lecture_video_question_options.id", ondelete="SET NULL"),
        nullable=True,
    )
    offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    from_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_offset_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default=generate_lecture_video_interaction_idempotency_key,
    )
    created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    thread: Mapped["Thread"] = relationship(
        "Thread", back_populates="lecture_video_interactions"
    )
    actor: Mapped["User | None"] = relationship("User", foreign_keys=[actor_user_id])
    question: Mapped["LectureVideoQuestion | None"] = relationship(
        "LectureVideoQuestion", foreign_keys=[question_id]
    )
    option: Mapped["LectureVideoQuestionOption | None"] = relationship(
        "LectureVideoQuestionOption", foreign_keys=[option_id]
    )

    __table_args__ = (
        UniqueConstraint("thread_id", "event_index"),
        UniqueConstraint("thread_id", "idempotency_key"),
        Index("lecture_video_interaction_thread_created_idx", "thread_id", "created"),
    )

    @classmethod
    async def create(
        cls, session: AsyncSession, data: dict
    ) -> "LectureVideoInteraction":
        payload = dict(data)
        idempotency_key = payload.get("idempotency_key")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            payload["idempotency_key"] = cls.generate_idempotency_key()
        interaction = LectureVideoInteraction(**payload)
        session.add(interaction)
        await session.flush()
        return interaction

    @staticmethod
    def generate_idempotency_key() -> str:
        return generate_lecture_video_interaction_idempotency_key()

    @classmethod
    async def get_by_thread_and_idempotency_key(
        cls, session: AsyncSession, thread_id: int, idempotency_key: str
    ) -> "LectureVideoInteraction | None":
        stmt = select(LectureVideoInteraction).where(
            LectureVideoInteraction.thread_id == thread_id,
            LectureVideoInteraction.idempotency_key == idempotency_key,
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_next_event_index(cls, session: AsyncSession, thread_id: int) -> int:
        return (
            await session.scalar(
                select(
                    func.coalesce(func.max(LectureVideoInteraction.event_index), 0)
                ).where(LectureVideoInteraction.thread_id == thread_id)
            )
        ) + 1

    @classmethod
    async def list_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> list["LectureVideoInteraction"]:
        stmt = (
            select(LectureVideoInteraction)
            .where(LectureVideoInteraction.thread_id == thread_id)
            .options(
                selectinload(LectureVideoInteraction.question).options(
                    selectinload(LectureVideoQuestion.options),
                    selectinload(LectureVideoQuestion.correct_option),
                ),
                selectinload(LectureVideoInteraction.option),
                selectinload(LectureVideoInteraction.actor),
            )
            .order_by(asc(LectureVideoInteraction.event_index))
        )
        return list((await session.scalars(stmt)).all())

    @classmethod
    async def list_question_history_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> list["LectureVideoInteraction"]:
        stmt = (
            select(LectureVideoInteraction)
            .where(
                LectureVideoInteraction.thread_id == thread_id,
                LectureVideoInteraction.event_type.in_(
                    [
                        schemas.LectureVideoInteractionEventType.QUESTION_PRESENTED,
                        schemas.LectureVideoInteractionEventType.ANSWER_SUBMITTED,
                    ]
                ),
            )
            .options(
                selectinload(LectureVideoInteraction.question).options(
                    selectinload(LectureVideoQuestion.options),
                    selectinload(LectureVideoQuestion.correct_option),
                ),
                selectinload(LectureVideoInteraction.option),
                selectinload(LectureVideoInteraction.actor),
            )
            .order_by(asc(LectureVideoInteraction.event_index))
        )
        return list((await session.scalars(stmt)).all())

    @classmethod
    async def get_latest_created_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> datetime | None:
        stmt = (
            select(LectureVideoInteraction.created)
            .where(LectureVideoInteraction.thread_id == thread_id)
            .order_by(desc(LectureVideoInteraction.event_index))
            .limit(1)
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_answered_question_ids_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> set[int]:
        stmt = select(distinct(LectureVideoInteraction.question_id)).where(
            LectureVideoInteraction.thread_id == thread_id,
            LectureVideoInteraction.question_id.is_not(None),
            LectureVideoInteraction.event_type
            == schemas.LectureVideoInteractionEventType.ANSWER_SUBMITTED,
        )
        return {int(question_id) for question_id in await session.scalars(stmt)}


class S3File(Base):
    __tablename__ = "s3_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    key = Column(String, nullable=False, unique=True)
    files = relationship("File", back_populates="s3_file")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        key: str,
        file_obj_ids: list[int] | None = None,
        file_ids: list[str] | None = None,
    ) -> "S3File":
        file_obj_ids = file_obj_ids or []
        file_ids = file_ids or []
        s3_file = S3File(key=key)
        session.add(s3_file)
        await session.flush()
        await session.refresh(s3_file)

        clauses = []
        if file_obj_ids:
            clauses.append(File.id.in_(file_obj_ids))
        if file_ids:
            clauses.append(File.file_id.in_(file_ids))
        if clauses:
            stmt = update(File).where(or_(*clauses)).values(s3_file_id=s3_file.id)
            await session.execute(stmt)
        return s3_file

    @classmethod
    async def get_s3_files_without_files(
        cls, session: AsyncSession
    ) -> AsyncGenerator["S3File", None]:
        """Returns an async generator of S3Files that are not linked to any File."""
        stmt = (
            select(S3File)
            .outerjoin(File, S3File.id == File.s3_file_id)
            .where(File.id.is_(None))
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.S3File

    @classmethod
    async def get_orphaned_by_ids(
        cls, session: AsyncSession, ids: Sequence[int]
    ) -> list["S3File"]:
        ids = [int(id_) for id_ in ids]
        if not ids:
            return []
        stmt = (
            select(S3File)
            .outerjoin(File, S3File.id == File.s3_file_id)
            .where(S3File.id.in_(ids), File.id.is_(None))
        )
        return list((await session.scalars(stmt)).all())

    @classmethod
    async def delete_by_ids(cls, session: AsyncSession, ids: Sequence[int]) -> None:
        ids = [int(id_) for id_ in ids]
        if not ids:
            return
        stmt = delete(S3File).where(S3File.id.in_(ids))
        await session.execute(stmt)


class File(Base):
    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    name = Column(String)
    content_type = Column(String)
    file_id = Column(String)
    class_id = Column(Integer, ForeignKey("classes.id"))
    uploader_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, default=None
    )
    private = Column(Boolean, default=False)
    s3_file_id = Column(
        Integer,
        ForeignKey("s3_files.id", ondelete="SET NULL", name="fk_files_s3_files"),
        nullable=True,
    )
    s3_file = relationship("S3File", uselist=False)
    class_ = relationship("Class", back_populates="files")
    classes = relationship(
        "Class", secondary=file_class_association, back_populates="files"
    )
    assistants_v2 = relationship(
        "Assistant",
        secondary=code_interpreter_file_assistant_association,
        back_populates="code_interpreter_files",
    )
    vector_stores = relationship(
        "VectorStore", secondary=file_vector_store_association, back_populates="files"
    )
    threads = relationship(
        "Thread",
        secondary=code_interpreter_file_thread_association,
        back_populates="code_interpreter_files",
    )
    threads_images = relationship(
        "Thread",
        secondary=image_file_thread_association,
        back_populates="image_files",
    )
    input_images = relationship(
        "MessagePart",
        back_populates="input_image_file",
        foreign_keys="MessagePart.input_image_file_object_id",
    )
    input_files = relationship(
        "MessagePart",
        back_populates="input_file",
        foreign_keys="MessagePart.input_file_object_id",
    )
    lecture_slide_input_sources = relationship(
        "LectureSlideSourceStoredObject",
        back_populates="openai_file",
        foreign_keys="LectureSlideSourceStoredObject.openai_file_object_id",
    )
    lecture_slide_additional_context_files = relationship(
        "LectureSlideAdditionalContextFile",
        back_populates="file",
        foreign_keys="LectureSlideAdditionalContextFile.file_object_id",
    )
    message_attachments_file_search = relationship(
        "Message",
        secondary=file_search_attachment_association,
        back_populates="file_search_attachments",
    )
    message_attachments_code_interpreter = relationship(
        "Message",
        secondary=code_interpreter_attachment_association,
        back_populates="code_interpreter_attachments",
    )
    anonymous_session_id = Column(
        Integer, ForeignKey("anonymous_sessions.id", ondelete="CASCADE"), nullable=True
    )
    anonymous_session = relationship(
        "AnonymousSession",
        back_populates="files",
        uselist=False,
    )
    anonymous_link_id = Column(
        Integer, ForeignKey("anonymous_links.id", ondelete="SET NULL"), nullable=True
    )
    anonymous_link = relationship(
        "AnonymousLink",
        back_populates="files",
        uselist=False,
    )

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def get_all_generator(
        cls, session: AsyncSession
    ) -> AsyncGenerator["File", None]:
        """Returns an async generator of all shared files in the database."""
        stmt = select(File).where(File.private.is_(False))
        result = await session.execute(stmt)
        for row in result:
            yield row.File

    @classmethod
    async def create(cls, session: AsyncSession, data: dict, class_id: int) -> "File":
        file = File(**data)
        session.add(file)
        await session.flush()
        await session.refresh(file)
        stmt = (
            _get_upsert_stmt(session)(file_class_association)
            .values(class_id=class_id, file_id=file.id)
            .on_conflict_do_nothing(
                index_elements=["file_id", "class_id"],
            )
        )
        await session.execute(stmt)
        return file

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "File":
        stmt = select(File).where(File.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_download(cls, session: AsyncSession, id_: int) -> "File":
        stmt = (
            select(File).where(File.id == int(id_)).options(selectinload(File.s3_file))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_delete_context(
        cls,
        session: AsyncSession,
        id_: int,
        *,
        for_update: bool = False,
    ) -> "File | None":
        stmt = (
            select(File)
            .where(File.id == int(id_))
            .options(
                selectinload(File.anonymous_session),
                selectinload(File.anonymous_link),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return await session.scalar(stmt)

    @classmethod
    async def get_by_file_id(
        cls, session: AsyncSession, file_id: str, *, class_id: int | None = None
    ) -> "File":
        stmt = select(File).where(File.file_id == file_id)
        if class_id is not None:
            stmt = stmt.where(File.classes.any(Class.id == class_id))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_file_id_with_download(
        cls, session: AsyncSession, file_id: str
    ) -> "File":
        stmt = (
            select(File)
            .where(File.file_id == file_id)
            .options(selectinload(File.s3_file))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_obj_id_by_file_id(cls, session: AsyncSession, file_id: str) -> "File":
        stmt = select(File.id).where(File.file_id == file_id)
        return await session.scalar(stmt)

    @classmethod
    async def delete(cls, session: AsyncSession, id_: int) -> None:
        stmt = delete(File).where(File.id == int(id_))
        await session.execute(stmt)

    @classmethod
    async def delete_multiple(
        cls, session: AsyncSession, ids: list[int]
    ) -> tuple[list["File"], list[int]]:
        if not ids:
            return [], []

        stmt = delete(File).where(File.id.in_(ids)).returning(File)
        result = await session.execute(stmt)

        deleted_rows = result.fetchall()
        deleted_files = [row[0] for row in deleted_rows]
        deleted_obj_ids = {row[0].id for row in deleted_rows}
        missing_ids = list(set(ids) - deleted_obj_ids)

        return deleted_files, missing_ids

    @classmethod
    async def delete_by_file_id(cls, session: AsyncSession, file_id: str) -> None:
        stmt = delete(File).where(File.file_id == file_id)
        await session.execute(stmt)

    @classmethod
    async def get_all_by_ids_if_exist(
        cls, session: AsyncSession, ids: list[int]
    ) -> List["File"]:
        if not ids:
            return []
        stmt = select(File).where(File.id.in_(ids))
        result = await session.execute(stmt)
        return [row.File for row in result]

    @classmethod
    async def get_all_by_id(cls, session: AsyncSession, ids: list[int]) -> list["File"]:
        return await cls.get_all_by_ids_if_exist(session, ids)

    @classmethod
    async def get_file_ids_for_class(
        cls, session: AsyncSession, class_id: int, file_ids: list[int]
    ) -> set[int]:
        if not file_ids:
            return set()
        stmt = select(file_class_association.c.file_id).where(
            file_class_association.c.class_id == class_id,
            file_class_association.c.file_id.in_(file_ids),
        )
        result = await session.execute(stmt)
        return {row[0] for row in result}

    @classmethod
    async def get_all_by_file_id(
        cls, session: AsyncSession, ids: List[str], *, class_id: int | None = None
    ) -> List["File"]:
        if not ids:
            return []
        stmt = select(File).where(File.file_id.in_(ids))
        if class_id is not None:
            stmt = stmt.where(File.classes.any(Class.id == class_id))
        result = await session.execute(stmt)
        return [row.File for row in result]

    @classmethod
    async def get_object_ids_by_file_id(
        cls, session: AsyncSession, ids: List[str], *, class_id: int | None = None
    ) -> List[int]:
        if not ids:
            return []
        stmt = select(File.id).where(File.file_id.in_(ids))
        if class_id is not None:
            stmt = stmt.where(File.classes.any(Class.id == class_id))
        result = await session.execute(stmt)
        return [row[0] for row in result]

    @classmethod
    async def get_id_tuple_by_file_id(
        cls, session: AsyncSession, ids: List[str], *, class_id: int | None = None
    ) -> AsyncGenerator[tuple[str, int], None]:
        stmt = select(File.file_id, File.id).where(File.file_id.in_(ids))
        if class_id is not None:
            stmt = stmt.where(File.classes.any(Class.id == class_id))
        result = await session.execute(stmt)
        for row in result:
            yield row

    @classmethod
    async def assistant_count_using_file(
        cls, session: AsyncSession, id_: int, class_id: int
    ) -> int:
        stmt = (
            select(func.count(distinct(Assistant.id)))
            .select_from(Assistant)
            .join(
                code_interpreter_file_assistant_association,
                code_interpreter_file_assistant_association.c.assistant_id
                == Assistant.id,
                isouter=True,
            )
            .join(
                VectorStore, VectorStore.id == Assistant.vector_store_id, isouter=True
            )
            .join(
                file_vector_store_association,
                file_vector_store_association.c.vector_store_id == VectorStore.id,
                isouter=True,
            )
            .join(
                LectureSlideDeck,
                Assistant.lecture_slide_deck_id == LectureSlideDeck.id,
                isouter=True,
            )
            .join(
                LectureSlideAdditionalContextFile,
                LectureSlideAdditionalContextFile.lecture_slide_deck_id
                == LectureSlideDeck.id,
                isouter=True,
            )
            .where(
                or_(
                    file_vector_store_association.c.file_id == id_,
                    code_interpreter_file_assistant_association.c.file_id == id_,
                    LectureSlideAdditionalContextFile.file_object_id == id_,
                )
            )
            .where(Assistant.class_id == class_id)
        )
        return await session.scalar(stmt)

    @classmethod
    async def assistant_count_using_files(
        cls, session: AsyncSession, ids: list[int], class_id: int
    ) -> List[tuple[int, int]]:
        vs_path = (
            select(
                file_vector_store_association.c.file_id.label("file_id"),
                Assistant.id.label("assistant_id"),
            )
            .join(
                VectorStore,
                file_vector_store_association.c.vector_store_id == VectorStore.id,
            )
            .join(Assistant, Assistant.vector_store_id == VectorStore.id)
            .where(
                file_vector_store_association.c.file_id.in_(ids),
                Assistant.class_id == class_id,
            )
        )

        ci_path = (
            select(
                code_interpreter_file_assistant_association.c.file_id.label("file_id"),
                Assistant.id.label("assistant_id"),
            )
            .join(
                Assistant,
                code_interpreter_file_assistant_association.c.assistant_id
                == Assistant.id,
            )
            .where(
                code_interpreter_file_assistant_association.c.file_id.in_(ids),
                Assistant.class_id == class_id,
            )
        )
        lecture_slide_context_path = (
            select(
                LectureSlideAdditionalContextFile.file_object_id.label("file_id"),
                Assistant.id.label("assistant_id"),
            )
            .join(
                LectureSlideDeck,
                LectureSlideDeck.id
                == LectureSlideAdditionalContextFile.lecture_slide_deck_id,
            )
            .join(Assistant, Assistant.lecture_slide_deck_id == LectureSlideDeck.id)
            .where(
                LectureSlideAdditionalContextFile.file_object_id.in_(ids),
                Assistant.class_id == class_id,
            )
        )

        files_and_assistants = union_all(
            vs_path, ci_path, lecture_slide_context_path
        ).subquery()

        stmt = select(
            files_and_assistants.c.file_id,
            func.count(distinct(files_and_assistants.c.assistant_id)),
        ).group_by(files_and_assistants.c.file_id)
        result = await session.execute(stmt)
        return result.all()

    @classmethod
    async def get_files_not_used_by_assistant(
        cls, session: AsyncSession, assistant_id: int, file_ids: list[int]
    ) -> list[int]:
        if not file_ids:
            return []

        vs_path = (
            select(file_vector_store_association.c.file_id.label("file_id"))
            .join(
                VectorStore,
                file_vector_store_association.c.vector_store_id == VectorStore.id,
            )
            .join(Assistant, Assistant.vector_store_id == VectorStore.id)
            .where(
                Assistant.id == assistant_id,
                file_vector_store_association.c.file_id.in_(file_ids),
            )
        )
        ci_path = (
            select(
                code_interpreter_file_assistant_association.c.file_id.label("file_id")
            )
            .join(
                Assistant,
                Assistant.id
                == code_interpreter_file_assistant_association.c.assistant_id,
            )
            .where(
                Assistant.id == assistant_id,
                code_interpreter_file_assistant_association.c.file_id.in_(file_ids),
            )
        )
        lecture_slide_context_path = (
            select(LectureSlideAdditionalContextFile.file_object_id.label("file_id"))
            .join(
                LectureSlideDeck,
                LectureSlideDeck.id
                == LectureSlideAdditionalContextFile.lecture_slide_deck_id,
            )
            .join(Assistant, Assistant.lecture_slide_deck_id == LectureSlideDeck.id)
            .where(
                Assistant.id == assistant_id,
                LectureSlideAdditionalContextFile.file_object_id.in_(file_ids),
            )
        )
        files_and_assistants = union_all(
            vs_path, ci_path, lecture_slide_context_path
        ).subquery()

        # Get the file IDs that ARE used by the assistant
        stmt = select(files_and_assistants.c.file_id).distinct()
        result = await session.execute(stmt)
        used_file_ids = {row[0] for row in result}

        # Return file IDs that are NOT used by the assistant
        return [file_id for file_id in file_ids if file_id not in used_file_ids]

    @classmethod
    async def remove_file_from_class(
        cls, session: AsyncSession, file_id: int, class_id: int
    ) -> None:
        stmt = delete(file_class_association).where(
            file_class_association.c.class_id == class_id,
            file_class_association.c.file_id == file_id,
        )
        await session.execute(stmt)

    @classmethod
    async def remove_files_from_class(
        cls, session: AsyncSession, file_ids: List[int], class_id: int
    ) -> None:
        if not file_ids:
            return
        stmt = delete(file_class_association).where(
            file_class_association.c.class_id == class_id,
            file_class_association.c.file_id.in_(file_ids),
        )
        await session.execute(stmt)

    @classmethod
    async def class_count_using_file(cls, session: AsyncSession, id_: int) -> int:
        stmt = (
            select(func.count())
            .select_from(file_class_association)
            .where(file_class_association.c.file_id == id_)
        )
        return await session.scalar(stmt)

    @classmethod
    async def class_count_using_files(
        cls, session: AsyncSession, ids: list[int]
    ) -> List[tuple[int, int]]:
        if not ids:
            return []
        stmt = (
            select(file_class_association.c.file_id, func.count())
            .group_by(file_class_association.c.file_id)
            .select_from(file_class_association)
            .where(file_class_association.c.file_id.in_(ids))
        )
        result = await session.execute(stmt)
        return result.all()

    @classmethod
    async def is_still_referenced_anywhere(
        cls, session: AsyncSession, id_: int
    ) -> bool:
        reference_queries = [
            select(code_interpreter_file_assistant_association.c.file_id).where(
                code_interpreter_file_assistant_association.c.file_id == id_
            ),
            select(code_interpreter_file_thread_association.c.file_id).where(
                code_interpreter_file_thread_association.c.file_id == id_
            ),
            select(image_file_thread_association.c.file_id).where(
                image_file_thread_association.c.file_id == id_
            ),
            select(file_vector_store_association.c.file_id).where(
                file_vector_store_association.c.file_id == id_
            ),
            select(file_search_attachment_association.c.file_id).where(
                file_search_attachment_association.c.file_id == id_
            ),
            select(code_interpreter_attachment_association.c.file_id).where(
                code_interpreter_attachment_association.c.file_id == id_
            ),
            select(Annotation.file_object_id).where(Annotation.file_object_id == id_),
            select(Annotation.vision_file_object_id).where(
                Annotation.vision_file_object_id == id_
            ),
            select(FileSearchCallResult.file_object_id).where(
                FileSearchCallResult.file_object_id == id_
            ),
            select(MessagePart.input_image_file_object_id).where(
                MessagePart.input_image_file_object_id == id_
            ),
            select(MessagePart.input_file_object_id).where(
                MessagePart.input_file_object_id == id_
            ),
            select(LectureSlideSourceStoredObject.openai_file_object_id).where(
                LectureSlideSourceStoredObject.openai_file_object_id == id_
            ),
            select(LectureSlideAdditionalContextFile.file_object_id).where(
                LectureSlideAdditionalContextFile.file_object_id == id_
            ),
        ]

        stmt = select(func.count()).select_from(
            union_all(*reference_queries).subquery()
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def add_files_to_class(
        cls, session: AsyncSession, class_id: int, file_ids: list[int]
    ) -> None:
        if not file_ids:
            return
        file_class_pairs = [(file_id, class_id) for file_id in file_ids]

        stmt = (
            _get_upsert_stmt(session)(file_class_association)
            .values(file_class_pairs)
            .on_conflict_do_nothing(
                index_elements=["file_id", "class_id"],
            )
        )
        await session.execute(stmt)


class VectorStore(Base):
    __tablename__ = "vector_stores"

    id: Mapped[int] = mapped_column(primary_key=True)
    version = Column(Integer, default=2)
    vector_store_id = Column(String, unique=True)
    type = Column(SQLEnum(schemas.VectorStoreType), nullable=False)
    class_id = Column(Integer, ForeignKey("classes.id"))
    expires_at = Column(DateTime(timezone=True), nullable=True)
    files = relationship(
        "File",
        secondary=file_vector_store_association,
        back_populates="vector_stores",
    )
    assistants: Mapped[List["Assistant"]] = relationship(
        "Assistant",
        back_populates="vector_store",
        foreign_keys="Assistant.vector_store_id",
    )
    threads: Mapped[List["Thread"]] = relationship(
        "Thread",
        back_populates="vector_store",
        foreign_keys="Thread.vector_store_id",
    )

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def create(
        cls, session: AsyncSession, data: dict, file_ids: list[str]
    ) -> int:
        vector_store = VectorStore(**data)
        session.add(vector_store)
        await session.flush()

        if file_ids:
            file_object_ids = await File.get_object_ids_by_file_id(
                session, file_ids, class_id=vector_store.class_id
            )
            file_vector_store_pairs = [
                (obj_id, vector_store.id) for obj_id in file_object_ids
            ]
            stmt = (
                _get_upsert_stmt(session)(file_vector_store_association)
                .values(file_vector_store_pairs)
                .on_conflict_do_nothing(
                    index_elements=["file_id", "vector_store_id"],
                )
            )
            await session.execute(stmt)

        await session.refresh(vector_store)
        return vector_store.id

    @classmethod
    async def get_vector_store_id_by_id(cls, session: AsyncSession, id_: int) -> str:
        stmt = select(VectorStore.vector_store_id).where(VectorStore.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def delete(cls, session: AsyncSession, id_: int) -> None:
        stmt = delete(file_vector_store_association).where(
            file_vector_store_association.c.vector_store_id == int(id_)
        )
        stmt_ = delete(VectorStore).where(VectorStore.id == int(id_))
        await session.execute(stmt)
        await session.execute(stmt_)

    @classmethod
    async def delete_return_file_ids(cls, session: AsyncSession, id_: int) -> List[int]:
        stmt = (
            delete(file_vector_store_association)
            .where(file_vector_store_association.c.vector_store_id == int(id_))
            .returning(file_vector_store_association.c.file_id)
        )

        stmt_ = delete(VectorStore).where(VectorStore.id == int(id_))
        result = await session.execute(stmt)
        file_ids = [row[0] for row in result.fetchall()]
        await session.execute(stmt_)
        return file_ids

    @classmethod
    async def get_files_by_id(cls, session: AsyncSession, id_: int) -> List["File"]:
        stmt = (
            select(VectorStore)
            .where(VectorStore.id == int(id_))
            .options(selectinload(VectorStore.files))
        )
        vector_store = await session.scalar(stmt)
        if not vector_store:
            return []
        return vector_store.files

    @classmethod
    async def get_file_obj_ids_by_id(cls, session: AsyncSession, id_: int) -> List[str]:
        stmt = (
            select(VectorStore)
            .where(VectorStore.id == int(id_))
            .options(selectinload(VectorStore.files))
        )
        vector_store = await session.scalar(stmt)
        if not vector_store:
            return []
        return [file.file_id for file in vector_store.files]

    @classmethod
    async def get_file_ids_by_id(
        cls, session: AsyncSession, id_: int
    ) -> AsyncGenerator[tuple[str, int], None]:
        stmt = (
            select(VectorStore)
            .where(VectorStore.id == int(id_))
            .options(selectinload(VectorStore.files))
        )
        vector_store = await session.scalar(stmt)
        if not vector_store:
            return
        for file in vector_store.files:
            yield file.file_id, file.id

    @classmethod
    async def get_file_names_ids_by_id(
        cls, session: AsyncSession, id_: int
    ) -> dict[str, str]:
        stmt = (
            select(VectorStore)
            .where(VectorStore.id == int(id_))
            .options(selectinload(VectorStore.files))
        )
        vector_store = await session.scalar(stmt)
        if not vector_store:
            return {}
        return {file.file_id: file.name for file in vector_store.files}

    @classmethod
    async def add_files(
        cls,
        session: AsyncSession,
        vector_store_id: int,
        file_ids: list[str],
        *,
        class_id: int,
    ) -> None:
        """Attach files using the resource's class already validated by the caller."""
        if not file_ids:
            return
        file_object_ids = await File.get_object_ids_by_file_id(
            session,
            file_ids,
            class_id=int(class_id),
        )
        file_vector_store_pairs = [
            (obj_id, vector_store_id) for obj_id in file_object_ids
        ]

        stmt = (
            _get_upsert_stmt(session)(file_vector_store_association)
            .values(file_vector_store_pairs)
            .on_conflict_do_nothing(
                index_elements=["file_id", "vector_store_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def add_files_return_id(
        cls,
        session: AsyncSession,
        vector_store_obj_id: int,
        file_ids: list[str],
        *,
        class_id: int,
    ) -> str:
        vector_store_id = await cls.get_vector_store_id_by_id(
            session, vector_store_obj_id
        )
        await cls.add_files(session, vector_store_obj_id, file_ids, class_id=class_id)
        return vector_store_id

    @classmethod
    async def sync_files(
        cls,
        session: AsyncSession,
        vector_store_obj_id: int,
        file_ids: list[str],
        max_files: int = 1000,
    ) -> tuple[str, list[str], list[str]]:
        current_file_ids = dict()
        current_file_ids = {
            file_id: file_obj_id
            async for file_id, file_obj_id in cls.get_file_ids_by_id(
                session, vector_store_obj_id
            )
        }

        vector_store = await cls.get_by_id(session, vector_store_obj_id)
        if not vector_store:
            raise ValueError(
                f"Vector store with id {vector_store_obj_id} does not exist."
            )

        new_file_ids = dict()
        new_file_ids = {
            file_id: file_obj_id
            async for file_id, file_obj_id in File.get_id_tuple_by_file_id(
                session, file_ids, class_id=vector_store.class_id
            )
        }

        file_ids_to_add = {
            k: v for k, v in new_file_ids.items() if k not in current_file_ids
        }
        file_ids_to_remove = {
            k: v for k, v in current_file_ids.items() if k not in new_file_ids
        }

        if (
            len(current_file_ids) - len(file_ids_to_remove) + len(file_ids_to_add)
            > max_files
        ):
            raise ValueError(
                f"The number of files in the vector store exceeds the limit of {max_files}."
            )
        vector_store_id = vector_store.vector_store_id

        if file_ids_to_remove:
            stmt = (
                delete(file_vector_store_association)
                .where(
                    file_vector_store_association.c.vector_store_id
                    == vector_store_obj_id
                )
                .where(
                    file_vector_store_association.c.file_id.in_(
                        file_ids_to_remove.values()
                    )
                )
            )
            await session.execute(stmt)

        if file_ids_to_add:
            await cls.add_files(
                session,
                vector_store_obj_id,
                list(file_ids_to_add.keys()),
                class_id=vector_store.class_id,
            )

        return (
            vector_store_id,
            list(file_ids_to_add.keys()),
            list(file_ids_to_remove.keys()),
        )

    @classmethod
    async def get_id_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> AsyncGenerator[int, None]:
        stmt = select(VectorStore).where(VectorStore.class_id == int(class_id))
        result = await session.execute(stmt)
        for row in result:
            yield row.VectorStore.id

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "VectorStore":
        stmt = select(VectorStore).where(VectorStore.id == int(id_))
        return await session.scalar(stmt)


class AnonymousLink(Base):
    __tablename__ = "anonymous_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    safety_identifier_uuid = Column(
        String, nullable=True, default=lambda: str(uuid.uuid4())
    )
    name = Column(String, nullable=True)
    share_token = Column(String, unique=True, nullable=False)
    assistant = relationship(
        "Assistant",
        secondary=assistant_link_association,
        back_populates="anonymous_links",
        uselist=False,
    )
    user = relationship("User", back_populates="anonymous_link")
    files = relationship(
        "File",
        back_populates="anonymous_link",
    )
    active = Column(Boolean, default=True)
    activated_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        share_token: str,
        assistant_id: int,
    ) -> "AnonymousLink":
        link = AnonymousLink(
            share_token=share_token,
            active=True,
            activated_at=func.now(),
        )
        session.add(link)
        await session.flush()
        await session.refresh(link)

        stmt = (
            _get_upsert_stmt(session)(assistant_link_association)
            .values(assistant_id=assistant_id, link_id=link.id)
            .on_conflict_do_nothing(
                index_elements=["assistant_id", "link_id"],
            )
        )
        await session.execute(stmt)
        return link

    @classmethod
    async def get_by_assistant_id(
        cls, session: AsyncSession, assistant_id: int
    ) -> List["AnonymousLink"]:
        stmt = (
            select(AnonymousLink)
            .join(assistant_link_association)
            .where(assistant_link_association.c.assistant_id == assistant_id)
        )
        result = await session.execute(stmt)
        return [row.AnonymousLink for row in result]

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "AnonymousLink":
        stmt = select(AnonymousLink).where(AnonymousLink.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_assistant(
        cls, session: AsyncSession, id_: int
    ) -> "AnonymousLink":
        stmt = (
            select(AnonymousLink)
            .where(AnonymousLink.id == int(id_))
            .options(selectinload(AnonymousLink.assistant))
        )
        return await session.scalar(stmt)

    @classmethod
    async def revoke(cls, session: AsyncSession, id_: int) -> "AnonymousLink":
        stmt = (
            update(AnonymousLink)
            .where(AnonymousLink.id == int(id_))
            .values(active=False, revoked_at=func.now())
            .returning(AnonymousLink)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()


mcp_server_tool_assistant_association = Table(
    "mcp_server_tool_assistant_associations",
    Base.metadata,
    Column("mcp_server_tool_id", Integer, ForeignKey("mcp_server_tools.id")),
    Column("assistant_id", Integer, ForeignKey("assistants.id")),
    Index(
        "mcp_server_tool_assistant_idx",
        "mcp_server_tool_id",
        "assistant_id",
        unique=True,
    ),
)


class Assistant(Base):
    __tablename__ = "assistants"

    id: Mapped[int] = mapped_column(primary_key=True)
    name = Column(String)
    version = Column(Integer, default=1)
    instructions = Column(String)
    interaction_mode = Column(
        SQLEnum(schemas.InteractionMode),
        server_default=schemas.InteractionMode.CHAT.name,
    )
    description = Column(String)
    notes = Column(String, nullable=True)
    assistant_id = Column(String)
    use_latex = Column(Boolean)
    use_mermaid = Column(Boolean, nullable=False, server_default="true")
    use_svg = Column(Boolean, nullable=False, server_default="true")
    use_image_descriptions = Column(Boolean)
    hide_prompt = Column(Boolean, default=False)
    locked = Column(Boolean, server_default="false")
    tools = Column(String)
    model = Column(String)
    lecture_check_instructions = Column(Text, nullable=True)
    lecture_generation_model = Column(String, nullable=True)
    lecture_gemini_model = Column(String, nullable=True)
    temperature = Column(Float, nullable=True)
    reasoning_effort = Column(Integer, nullable=True)
    verbosity = Column(Integer, nullable=True)
    realtime_vad_mode = Column(SQLEnum(schemas.RealtimeVadMode), nullable=True)
    realtime_eagerness = Column(
        SQLEnum(schemas.RealtimeEagerness),
        nullable=True,
        default=schemas.RealtimeEagerness.AUTO,
    )
    realtime_vad_threshold = Column(Float, nullable=True)
    realtime_vad_prefix_padding_ms = Column(Integer, nullable=True)
    realtime_vad_silence_duration_ms = Column(Integer, nullable=True)
    realtime_vad_idle_timeout_ms = Column(Integer, nullable=True)
    realtime_voice = Column(SQLEnum(schemas.RealtimeVoice), nullable=True)
    realtime_speed = Column(Float, nullable=True)
    realtime_noise_reduction = Column(
        SQLEnum(schemas.RealtimeNoiseReduction), nullable=True
    )
    realtime_transcription_model = Column(
        SQLEnum(schemas.RealtimeTranscriptionModel), nullable=True
    )
    elevenlabs_stability = Column(Float, nullable=True)
    elevenlabs_similarity_boost = Column(Float, nullable=True)
    elevenlabs_use_speaker_boost = Column(Boolean, nullable=True)
    elevenlabs_style = Column(Float, nullable=True)
    elevenlabs_speed = Column(Float, nullable=True)
    elevenlabs_config: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    assistant_should_message_first = Column(Boolean, server_default="false")
    allow_lesson_timeline_bypass = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    should_record_user_information = Column(Boolean, server_default="false")
    prevent_user_thread_deletion = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    disable_prompt_randomization = Column(
        Boolean, nullable=False, server_default="false"
    )
    allow_user_file_uploads = Column(Boolean, server_default="true")
    allow_user_image_uploads = Column(Boolean, server_default="true")
    input_moderation_enabled = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    hide_reasoning_summaries = Column(Boolean, server_default="true")
    hide_file_search_result_quotes = Column(Boolean, server_default="true")
    hide_file_search_document_names = Column(Boolean, server_default="false")
    hide_file_search_queries = Column(Boolean, server_default="true")
    hide_web_search_sources = Column(Boolean, server_default="false")
    hide_web_search_actions = Column(Boolean, server_default="false")
    hide_code_interpreter_code = Column(Boolean, server_default="false")
    hide_code_interpreter_output = Column(Boolean, server_default="false")
    hide_mcp_server_call_details = Column(Boolean, server_default="true")
    mcp_server_tools = relationship(
        "MCPServerTool", secondary=mcp_server_tool_assistant_association
    )
    class_id = Column(Integer, ForeignKey("classes.id"))
    class_ = relationship("Class", back_populates="assistants", foreign_keys=[class_id])
    avatar_file_id = Column(
        Integer,
        ForeignKey(
            "files.id",
            ondelete="SET NULL",
            name="fk_assistants_avatar_file_id_files",
        ),
        nullable=True,
    )
    avatar_file = relationship("File", foreign_keys=[avatar_file_id], uselist=False)
    threads = relationship("Thread", back_populates="assistant")
    code_interpreter_files = relationship(
        "File",
        secondary=code_interpreter_file_assistant_association,
        back_populates="assistants_v2",
    )
    lecture_video_id = Column(
        Integer,
        ForeignKey(
            "lecture_videos.id", name="fk_assistants_lecture_video_id_lecture_video"
        ),
        unique=True,
    )
    lecture_video = relationship(
        "LectureVideo", back_populates="assistants", uselist=False
    )
    lecture_slide_deck_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_decks.id",
            name="fk_assistants_lecture_slide_deck_id_lecture_slide_deck",
        ),
        nullable=True,
        unique=True,
    )
    lecture_slide_deck = relationship(
        "LectureSlideDeck", back_populates="assistants", uselist=False
    )
    vector_store_id = Column(
        Integer,
        ForeignKey(
            "vector_stores.id", name="fk_assistants_vector_store_id_vector_store"
        ),
    )
    vector_store = relationship(
        "VectorStore", back_populates="assistants", uselist=False
    )
    anonymous_links = relationship(
        "AnonymousLink",
        secondary=assistant_link_association,
        back_populates="assistant",
    )
    creator_id = Column(Integer, ForeignKey("users.id"))
    creator = relationship("User", back_populates="assistants")
    published = Column(DateTime(timezone=True), index=True, nullable=True)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())

    @staticmethod
    def _copy_context_loader_options() -> tuple[Load, ...]:
        return (
            selectinload(Assistant.avatar_file).selectinload(File.s3_file),
            selectinload(Assistant.code_interpreter_files),
            selectinload(Assistant.mcp_server_tools),
            selectinload(Assistant.lecture_video).options(
                undefer(LectureVideo.manifest_data),
                undefer(LectureVideo.transcript_data),
                undefer(LectureVideo.generation_prompt),
                selectinload(LectureVideo.stored_object),
            ),
            selectinload(Assistant.lecture_video).selectinload(LectureVideo.questions),
            selectinload(Assistant.lecture_video)
            .selectinload(LectureVideo.questions)
            .selectinload(LectureVideoQuestion.options),
            selectinload(Assistant.lecture_video)
            .selectinload(LectureVideo.questions)
            .selectinload(LectureVideoQuestion.correct_option),
            selectinload(Assistant.lecture_video)
            .selectinload(LectureVideo.questions)
            .selectinload(LectureVideoQuestion.intro_narration)
            .selectinload(LectureVideoNarration.stored_object),
            selectinload(Assistant.lecture_video)
            .selectinload(LectureVideo.questions)
            .selectinload(LectureVideoQuestion.options)
            .selectinload(LectureVideoQuestionOption.post_narration)
            .selectinload(LectureVideoNarration.stored_object),
            selectinload(Assistant.lecture_slide_deck).options(
                undefer(LectureSlideDeck.generation_prompt),
                undefer(LectureSlideDeck.narration_prompt),
                undefer(LectureSlideDeck.transcript_data),
                undefer(LectureSlideDeck.context_data),
                selectinload(LectureSlideDeck.source_stored_object),
                selectinload(LectureSlideDeck.additional_context_files).selectinload(
                    LectureSlideAdditionalContextFile.file
                ),
                selectinload(LectureSlideDeck.pages),
                selectinload(LectureSlideDeck.questions),
            ),
        )

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int | None
    ) -> Optional["Assistant"]:
        if not id_:
            return None
        stmt = select(Assistant).where(Assistant.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_lecture_video(
        cls, session: AsyncSession, id_: int | None
    ) -> Optional["Assistant"]:
        if not id_:
            return None
        stmt = (
            select(Assistant)
            .where(Assistant.id == int(id_))
            .options(
                selectinload(Assistant.lecture_video).options(
                    undefer(LectureVideo.generation_prompt),
                    selectinload(LectureVideo.stored_object),
                ),
                selectinload(Assistant.lecture_slide_deck).options(
                    undefer(LectureSlideDeck.generation_prompt),
                    undefer(LectureSlideDeck.narration_prompt),
                    selectinload(LectureSlideDeck.source_stored_object),
                    selectinload(
                        LectureSlideDeck.additional_context_files
                    ).selectinload(LectureSlideAdditionalContextFile.file),
                    selectinload(LectureSlideDeck.pages),
                ),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_lecture_video_id(
        cls,
        session: AsyncSession,
        lecture_video_id: int,
        *,
        exclude_assistant_id: int | None = None,
    ) -> Optional["Assistant"]:
        stmt = select(Assistant).where(Assistant.lecture_video_id == lecture_video_id)
        if exclude_assistant_id is not None:
            stmt = stmt.where(Assistant.id != exclude_assistant_id)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_lecture_slide_deck_id(
        cls,
        session: AsyncSession,
        lecture_slide_deck_id: int,
        *,
        exclude_assistant_id: int | None = None,
    ) -> Optional["Assistant"]:
        stmt = select(Assistant).where(
            Assistant.lecture_slide_deck_id == lecture_slide_deck_id
        )
        if exclude_assistant_id is not None:
            stmt = stmt.where(Assistant.id != exclude_assistant_id)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_ci_files(
        cls, session: AsyncSession, id_: int | None
    ) -> Optional["Assistant"]:
        if not id_:
            return None
        stmt = (
            select(Assistant)
            .where(Assistant.id == int(id_))
            .options(selectinload(Assistant.code_interpreter_files))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_ci_files_mcp(
        cls, session: AsyncSession, id_: int | None
    ) -> Optional["Assistant"]:
        if not id_:
            return None
        stmt = (
            select(Assistant)
            .where(Assistant.id == int(id_))
            .options(selectinload(Assistant.code_interpreter_files))
            .options(selectinload(Assistant.mcp_server_tools))
            .options(
                selectinload(Assistant.lecture_video).options(
                    undefer(LectureVideo.manifest_data),
                    undefer(LectureVideo.transcript_data),
                    undefer(LectureVideo.generation_prompt),
                    selectinload(LectureVideo.stored_object),
                )
            )
            .options(
                selectinload(Assistant.lecture_slide_deck).options(
                    undefer(LectureSlideDeck.generation_prompt),
                    undefer(LectureSlideDeck.narration_prompt),
                    undefer(LectureSlideDeck.transcript_data),
                    undefer(LectureSlideDeck.context_data),
                    selectinload(LectureSlideDeck.source_stored_object),
                    selectinload(
                        LectureSlideDeck.additional_context_files
                    ).selectinload(LectureSlideAdditionalContextFile.file),
                    selectinload(LectureSlideDeck.pages),
                    selectinload(LectureSlideDeck.questions).selectinload(
                        LectureSlideQuestion.options
                    ),
                    selectinload(LectureSlideDeck.questions).selectinload(
                        LectureSlideQuestion.correct_option
                    ),
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_copy_context(
        cls, session: AsyncSession, id_: int | None
    ) -> Optional["Assistant"]:
        if not id_:
            return None
        stmt = (
            select(Assistant)
            .where(Assistant.id == int(id_))
            .options(*cls._copy_context_loader_options())
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> List["Assistant"]:
        stmt = select(Assistant).where(Assistant.class_id == int(class_id))
        result = await session.execute(stmt)
        return [row.Assistant for row in result]

    @classmethod
    async def get_by_class_id_with_lecture_video(
        cls, session: AsyncSession, class_id: int
    ) -> List["Assistant"]:
        stmt = (
            select(Assistant)
            .where(Assistant.class_id == int(class_id))
            .options(
                selectinload(Assistant.lecture_video).options(
                    undefer(LectureVideo.generation_prompt),
                    selectinload(LectureVideo.stored_object),
                ),
                selectinload(Assistant.lecture_slide_deck).options(
                    undefer(LectureSlideDeck.generation_prompt),
                    undefer(LectureSlideDeck.narration_prompt),
                    selectinload(LectureSlideDeck.source_stored_object),
                    selectinload(
                        LectureSlideDeck.additional_context_files
                    ).selectinload(LectureSlideAdditionalContextFile.file),
                    selectinload(LectureSlideDeck.pages),
                ),
            )
        )
        result = await session.execute(stmt)
        return [row.Assistant for row in result]

    @classmethod
    async def async_get_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> AsyncGenerator[int, None]:
        stmt = select(Assistant.id).where(Assistant.class_id == int(class_id))
        result = await session.execute(stmt)
        for row in result:
            yield row.id

    @classmethod
    async def async_get_id_name_by_class_id(
        cls, session: AsyncSession, class_id: int, version: int | None = None
    ) -> AsyncGenerator[tuple[int, str], None]:
        stmt = select(Assistant.id, Assistant.name).where(
            Assistant.class_id == int(class_id)
        )
        if version is not None:
            stmt = stmt.where(Assistant.version == version)
        result = await session.execute(stmt)
        for row in result:
            yield row.id, row.name

    @classmethod
    async def get_all_by_id(
        cls, session: AsyncSession, ids: List[int]
    ) -> List["Assistant"]:
        if not ids:
            return []
        stmt = select(Assistant).where(Assistant.id.in_([int(id_) for id_ in ids]))
        result = await session.execute(stmt)
        return [row.Assistant for row in result]

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        data: schemas.CreateAssistant,
        *,
        class_id: int,
        user_id: int,
        assistant_id: str | None = None,
        vector_store_id: int | None = None,
        lecture_video_id: int | None = None,
        lecture_slide_deck_id: int | None = None,
        version: int = 1,
    ) -> "Assistant":
        params = data.model_dump()
        code_interpreter_file_ids = params.pop("code_interpreter_file_ids", [])
        params.pop("lecture_video_id", None)
        params.pop("lecture_video_manifest", None)
        params.pop("lecture_slide_deck_id", None)
        params.pop("lecture_slide_page_notes", None)
        params.pop("lecture_slide_content_items", None)
        params.pop("lecture_slide_additional_context_file_ids", None)
        params.pop("lecture_slide_additional_context_file_metadata", None)
        params.pop("lecture_slide_questions", None)
        params.pop("narration_prompt", None)
        params.pop("voice_id", None)
        if data.interaction_mode != schemas.InteractionMode.VOICE:
            for field in (
                "realtime_vad_mode",
                "realtime_eagerness",
                "realtime_vad_threshold",
                "realtime_vad_prefix_padding_ms",
                "realtime_vad_silence_duration_ms",
                "realtime_vad_idle_timeout_ms",
                "realtime_voice",
                "realtime_speed",
                "realtime_noise_reduction",
                "realtime_transcription_model",
            ):
                params[field] = None
        if data.interaction_mode not in {
            schemas.InteractionMode.LECTURE_VIDEO,
            schemas.InteractionMode.LECTURE_SLIDES,
        }:
            for field in (
                "elevenlabs_stability",
                "elevenlabs_similarity_boost",
                "elevenlabs_use_speaker_boost",
                "elevenlabs_style",
                "elevenlabs_speed",
            ):
                params[field] = None
            params["elevenlabs_config"] = None
        params["tools"] = json.dumps(params["tools"])
        params["class_id"] = int(class_id)
        params["creator_id"] = int(user_id)
        params["assistant_id"] = assistant_id
        params["published"] = func.now() if data.published else None
        params["use_latex"] = data.use_latex
        params["use_mermaid"] = data.use_mermaid
        params["use_svg"] = data.use_svg
        params["use_image_descriptions"] = data.use_image_descriptions
        params["vector_store_id"] = vector_store_id
        params["lecture_video_id"] = lecture_video_id
        params["lecture_slide_deck_id"] = lecture_slide_deck_id
        params["version"] = version

        assistant = Assistant(**params)
        session.add(assistant)
        await session.flush()

        if code_interpreter_file_ids:
            code_interpreter_file_object_ids = await File.get_object_ids_by_file_id(
                session, code_interpreter_file_ids, class_id=int(class_id)
            )
            file_assistant_pairs = [
                (obj_id, assistant.id) for obj_id in code_interpreter_file_object_ids
            ]
            stmt = (
                _get_upsert_stmt(session)(code_interpreter_file_assistant_association)
                .values(file_assistant_pairs)
                .on_conflict_do_nothing(
                    index_elements=["file_id", "assistant_id"],
                )
            )
            await session.execute(stmt)

        await session.refresh(assistant)
        return assistant

    @classmethod
    async def delete(cls, session: AsyncSession, id_: int) -> None:
        mcp_stmt = delete(mcp_server_tool_assistant_association).where(
            mcp_server_tool_assistant_association.c.assistant_id == int(id_)
        )
        stmt = delete(Assistant).where(Assistant.id == int(id_))
        await session.execute(mcp_stmt)
        await session.execute(stmt)

    @classmethod
    async def get_count_by_model(cls, session: AsyncSession) -> list[tuple[str, int]]:
        stmt = select(Assistant.model, func.count(Assistant.id)).group_by(
            Assistant.model
        )
        result = await session.execute(stmt)
        return result.all()

    @classmethod
    async def get_by_model_with_stats(
        cls, session: AsyncSession, model: str
    ) -> List["Assistant"]:
        stmt = (
            select(
                Assistant.id,
                Assistant.name,
                Assistant.class_id,
                Assistant.updated,
                Assistant.created,
                func.max(Thread.last_activity).label("last_activity"),
                Class.name.label("class_name"),
            )
            .outerjoin(Assistant.threads)
            .join(Assistant.class_)
            .where(Assistant.model == model)
            .group_by(
                Assistant.id,
                Assistant.class_id,
                Assistant.updated,
                Assistant.created,
                Class.name,
            )
        )
        result = await session.execute(stmt)
        return result.all()

    @classmethod
    async def get_by_model(cls, session: AsyncSession, model: str) -> List["Assistant"]:
        stmt = select(Assistant).where(Assistant.model == model)
        result = await session.execute(stmt)
        return [row.Assistant for row in result]

    @classmethod
    async def get_by_class_id_models(
        cls, session: AsyncSession, class_id: int, models: list[str]
    ) -> AsyncGenerator["Assistant", None]:
        stmt = select(Assistant).where(
            and_(
                Assistant.class_id == class_id,
                Assistant.model.in_(models),
            )
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.Assistant

    @classmethod
    async def async_get_published(
        cls,
        session: AsyncSession,
        class_id: int,
        user_ids: list[int] | None = None,
        version: int | None = None,
    ) -> AsyncGenerator["Assistant", None]:
        condition = [Assistant.published.is_not(None)]
        if user_ids:
            condition.append(Assistant.creator_id.in_(user_ids))
        if version:
            condition.append(Assistant.version == version)

        stmt = (
            select(Assistant)
            .where(
                and_(
                    Assistant.class_id == class_id,
                    *condition,
                )
            )
            .options(*cls._copy_context_loader_options())
        )

        result = await session.execute(stmt)

        for row in result:
            yield row.Assistant

    @classmethod
    async def get_published_for_lti_picker(
        cls, session: AsyncSession, class_id: int
    ) -> list["Assistant"]:
        """Load only the published assistant fields needed by the Canvas picker."""
        stmt = (
            select(Assistant)
            .where(
                Assistant.class_id == int(class_id),
                Assistant.published.is_not(None),
            )
            .options(selectinload(Assistant.creator))
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @classmethod
    async def copy_code_interpreter_files(
        cls, session: AsyncSession, old_assistant_id: int, new_assistant_id: int
    ) -> None:
        """Copy code interpreter files from one assistant to another."""
        source_rows = select(
            code_interpreter_file_assistant_association.c.file_id,
            literal(new_assistant_id).label("assistant_id"),
        ).where(
            code_interpreter_file_assistant_association.c.assistant_id
            == old_assistant_id
        )

        stmt = (
            _get_upsert_stmt(session)(code_interpreter_file_assistant_association)
            .from_select(["file_id", "assistant_id"], source_rows)
            .on_conflict_do_nothing(
                index_elements=["file_id", "assistant_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def get_code_interpreter_file_obj_ids_by_assistant_id(
        cls, session: AsyncSession, assistant_id: int
    ) -> list[str]:
        stmt = (
            select(File.file_id)
            .join(code_interpreter_file_assistant_association)
            .where(
                code_interpreter_file_assistant_association.c.assistant_id
                == assistant_id
            )
        )
        result = await session.execute(stmt)
        return [row[0] for row in result]

    @classmethod
    async def update_all_assistants_private_class(
        cls, session: AsyncSession, class_id: int
    ) -> None:
        stmt = (
            update(Assistant)
            .where(Assistant.class_id == class_id)
            .values(should_record_user_information=False)
        )
        await session.execute(stmt)

    @classmethod
    async def get_all_assistants_by_version(
        cls, session: AsyncSession, version: int
    ) -> AsyncGenerator["Assistant", None]:
        """Get all assistants by version."""
        stmt = select(Assistant).where(Assistant.version == version)
        result = await session.execute(stmt)
        for assistant in result:
            yield assistant.Assistant

    @classmethod
    async def get_all_openai_assistants_by_version_and_interaction_mode(
        cls,
        session: AsyncSession,
        version: int,
        interaction_mode: schemas.InteractionMode,
    ) -> AsyncGenerator["Assistant", None]:
        """Get all assistants by version and interaction mode."""
        stmt = (
            select(Assistant)
            .join(Assistant.class_)
            .outerjoin(Class.api_key_obj)
            .where(
                and_(
                    Assistant.version == version,
                    Assistant.interaction_mode == interaction_mode,
                    or_(
                        APIKey.provider == "openai",
                        Class.api_key.is_not(None),
                    ),
                )
            )
        )
        result = await session.execute(stmt)
        for assistant in result:
            yield assistant.Assistant

    @classmethod
    async def synchronize_assistant_mcp_server_tools(
        cls,
        session: AsyncSession,
        assistant_id: int,
        mcp_tool_ids: list[int],
        skip_delete=False,
    ) -> None:
        """Synchronize MCP server tools for an assistant."""
        if not skip_delete:
            if mcp_tool_ids:
                delete_stmt = (
                    delete(mcp_server_tool_assistant_association)
                    .where(
                        mcp_server_tool_assistant_association.c.assistant_id
                        == assistant_id
                    )
                    .where(
                        mcp_server_tool_assistant_association.c.mcp_server_tool_id.not_in(
                            mcp_tool_ids
                        )
                    )
                )
            else:
                delete_stmt = delete(mcp_server_tool_assistant_association).where(
                    mcp_server_tool_assistant_association.c.assistant_id == assistant_id
                )
            await session.execute(delete_stmt)

        if not mcp_tool_ids:
            return
        stmt = (
            _get_upsert_stmt(session)(mcp_server_tool_assistant_association)
            .values([(tool_id, assistant_id) for tool_id in mcp_tool_ids])
            .on_conflict_do_nothing(
                index_elements=["mcp_server_tool_id", "assistant_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def get_mcp_tool_ids_by_assistant_id(
        cls, session: AsyncSession, assistant_id: int
    ) -> List[int]:
        stmt = select(mcp_server_tool_assistant_association.c.mcp_server_tool_id).where(
            mcp_server_tool_assistant_association.c.assistant_id == assistant_id
        )
        result = await session.execute(stmt)
        return [row[0] for row in result]


class LMSClass(Base):
    __tablename__ = "lms_classes"
    __table_args__ = (
        UniqueConstraint("lms_id", "lms_tenant", "lms_type", name="_id_lms_uc"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lms_id = Column(Integer, nullable=False)
    lms_tenant = Column(String, nullable=False)
    lms_type = Column(SQLEnum(schemas.LMSType), nullable=False)
    name = Column(String)
    course_code = Column(String)
    term = Column(String)
    classes = relationship("Class", back_populates="lms_class")

    @classmethod
    async def create_or_update(
        cls, session: AsyncSession, request: schemas.LMSClassRequest
    ) -> "LMSClass":
        stmt = (
            _get_upsert_stmt(session)(LMSClass)
            .values(
                name=request.name,
                term=request.term,
                course_code=request.course_code,
                lms_id=request.lms_id,
                lms_tenant=request.lms_tenant,
                lms_type=request.lms_type,
            )
            .on_conflict_do_update(
                index_elements=[
                    LMSClass.lms_id,
                    LMSClass.lms_tenant,
                    LMSClass.lms_type,
                ],
                set_=dict(
                    name=request.name,
                    term=request.term,
                    course_code=request.course_code,
                ),
            )
            .returning(LMSClass)
        )
        return await session.scalar(stmt)

    @classmethod
    async def delete_if_unused(cls, session: AsyncSession, id_: int) -> None:
        """Check if a Pingpong class is connected to this LMS class, delete otherwise."""
        stmt = select(Class).where(Class.lms_class_id == id_)
        lms_class = await session.scalar(stmt)

        if not lms_class:
            stmt_ = delete(LMSClass).where(LMSClass.id == id_)
            await session.execute(stmt_)


class LTIClass(Base):
    __tablename__ = "lti_classes"
    __table_args__ = (
        UniqueConstraint(
            "registration_id",
            "course_id",
            name="_lti_registration_course_id_uc",
        ),
        Index("idx_lti_classes_registration_id", "registration_id"),
        Index("idx_lti_classes_class_id", "class_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    registration_id = Column(
        Integer, ForeignKey("lti_registrations.id", ondelete="CASCADE"), nullable=False
    )

    lti_status = Column(SQLEnum(schemas.LTIStatus), nullable=False)
    last_synced = Column(DateTime(timezone=True), nullable=True)
    last_sync_error = Column(String, nullable=True)
    context_memberships_url = Column(String, nullable=True)

    setup_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    lti_platform = Column(SQLEnum(schemas.LMSPlatform), nullable=False)
    course_id = Column(String, nullable=False)
    resource_link_id = Column(String, nullable=True)
    course_name = Column(String, nullable=True)
    course_code = Column(String, nullable=True)
    course_term = Column(String, nullable=True)
    class_id = Column(
        Integer, ForeignKey("classes.id", ondelete="CASCADE"), nullable=True
    )

    setup_user = relationship("User", foreign_keys=[setup_user_id])
    registration = relationship("LTIRegistration", back_populates="lti_classes")
    class_ = relationship("Class", back_populates="lti_classes")

    @classmethod
    async def get_by_registration_and_course_id(
        cls, session: AsyncSession, registration_id: int, course_id: str
    ) -> "LTIClass | None":
        stmt = select(LTIClass).where(
            and_(
                LTIClass.registration_id == registration_id,
                LTIClass.course_id == course_id,
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_linked_by_canvas_account_lti_guid_and_course_id(
        cls, session: AsyncSession, canvas_account_lti_guid: str, course_id: str
    ) -> "LTIClass | None":
        stmt = (
            select(LTIClass)
            .join(LTIClass.registration)
            .where(
                and_(
                    LTIRegistration.canvas_account_lti_guid == canvas_account_lti_guid,
                    LTIClass.course_id == course_id,
                    LTIClass.lti_status.in_(
                        [
                            schemas.LTIStatus.LINKED,
                            schemas.LTIStatus.ERROR,
                        ]
                    ),
                )
            )
            .options(selectinload(LTIClass.registration))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_setup(
        cls, session: AsyncSession, lti_class_id: int
    ) -> "LTIClass | None":
        """Get an LTIClass with registration and institutions loaded for setup."""
        stmt = (
            select(LTIClass)
            .where(LTIClass.id == lti_class_id)
            .options(
                selectinload(LTIClass.registration).selectinload(
                    LTIRegistration.institutions
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> List["LTIClass"]:
        stmt = (
            select(LTIClass)
            .where(
                and_(
                    LTIClass.class_id == class_id,
                    or_(
                        LTIClass.lti_status == schemas.LTIStatus.LINKED,
                        LTIClass.lti_status == schemas.LTIStatus.ERROR,
                    ),
                )
            )
            .options(selectinload(LTIClass.registration))
        )
        result = await session.execute(stmt)
        return [row[0] for row in result]

    @classmethod
    async def get_all_to_sync(
        cls,
        session: AsyncSession,
        sync_classes_with_error_status: bool = False,
    ) -> AsyncGenerator["LTIClass", None]:
        lti_status_condition = (
            or_(
                LTIClass.lti_status == schemas.LTIStatus.LINKED,
                LTIClass.lti_status == schemas.LTIStatus.ERROR,
            )
            if sync_classes_with_error_status
            else LTIClass.lti_status == schemas.LTIStatus.LINKED
        )

        stmt = select(LTIClass).where(
            and_(
                LTIClass.class_id.is_not(None),
                LTIClass.setup_user_id.is_not(None),
                lti_status_condition,
            )
        )
        result = await session.execute(stmt)
        for row in result.scalars():
            yield row

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "LTIClass | None":
        stmt = select(LTIClass).where(LTIClass.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_registration(
        cls, session: AsyncSession, id_: int
    ) -> "LTIClass | None":
        stmt = (
            select(LTIClass)
            .where(LTIClass.id == int(id_))
            .options(selectinload(LTIClass.registration))
        )
        return await session.scalar(stmt)

    @classmethod
    async def delete(cls, session: AsyncSession, id_: int) -> None:
        stmt = delete(LTIClass).where(LTIClass.id == int(id_))
        await session.execute(stmt)

    @classmethod
    async def remove_lti_sync(
        cls,
        session: AsyncSession,
        lti_class_id: int,
        class_id: int,
        lms_type: schemas.LMSType,
        keep_users: bool = True,
    ) -> list[int]:
        user_ids = []
        if not keep_users:
            stmt_ = select(UserClassRole).where(
                and_(
                    UserClassRole.lti_class_id == lti_class_id,
                    UserClassRole.class_id == class_id,
                    UserClassRole.lms_type == lms_type,
                )
            )
            result = await session.execute(stmt_)
            users = result.scalars().all()
            user_ids = [user.user_id for user in users]

            for user in users:
                await session.delete(user)
        else:
            stmt_ = (
                update(UserClassRole)
                .where(
                    and_(
                        UserClassRole.lti_class_id == lti_class_id,
                        UserClassRole.class_id == class_id,
                        UserClassRole.lms_type == lms_type,
                    )
                )
                .values(lti_class_id=None, lms_tenant=None, lms_type=None)
            )
            await session.execute(stmt_)
        await session.flush()
        return user_ids


class APIKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint(
            "api_key",
            "provider",
            name="_key_provider_uc",
        ),
        Index("api_key_available_as_default_idx", "available_as_default"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name = Column(String, nullable=True)
    provider = Column(String, nullable=False)
    api_key = Column(String, nullable=False)
    classes: Mapped[List["Class"]] = relationship("Class", back_populates="api_key_obj")
    class_credentials: Mapped[List["ClassCredential"]] = relationship(
        "ClassCredential",
        back_populates="api_key_obj",
    )
    endpoint = Column(String, nullable=True)
    api_version = Column(String, nullable=True)
    region = Column(String, nullable=True)
    available_as_default = Column(Boolean, default=False)

    @property
    def redacted_api_key(self) -> str:
        return schemas.mask_api_key_value(self.api_key)

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "APIKey | None":
        stmt = select(APIKey).where(APIKey.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def create_or_update(
        cls,
        session: AsyncSession,
        api_key: str,
        provider: str,
        endpoint: str | None = None,
        api_version: str | None = None,
        region: str | None = None,
        available_as_default: bool = False,
    ) -> "APIKey":
        insert_stmt = _get_upsert_stmt(session)(APIKey).values(
            api_key=api_key,
            provider=provider,
            endpoint=endpoint,
            api_version=api_version,
            region=region,
            available_as_default=available_as_default,
        )
        if available_as_default:
            set_available_as_default = True
        else:
            set_available_as_default = APIKey.available_as_default
        update_values = dict(
            api_version=api_version,
            available_as_default=set_available_as_default,
        )
        if region is not None:
            update_values["region"] = region
        stmt = insert_stmt.on_conflict_do_update(
            index_elements=[APIKey.api_key, APIKey.provider],
            set_=update_values,
        ).returning(APIKey)
        return await session.scalar(stmt)

    @classmethod
    async def get_all_default_keys(cls, session: AsyncSession) -> List["APIKey"]:
        stmt = select(APIKey).where(APIKey.available_as_default.is_(True))
        result = await session.execute(stmt)
        return [row[0] for row in result]

    @classmethod
    async def get_azure_keys_with_no_region_info(
        cls, session: AsyncSession
    ) -> AsyncGenerator["APIKey", None]:
        """Get all Azure keys with no region info."""
        stmt = (
            select(APIKey)
            .where(APIKey.provider == "azure")
            .where(APIKey.region.is_(None))
        )
        result = await session.execute(stmt)
        for row in result:
            yield row[0]


class Class(Base):
    __tablename__ = "classes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name = Column(String)
    institution_id = Column(Integer, ForeignKey("institutions.id"))
    institution = relationship("Institution", back_populates="classes")
    assistants: Mapped[List["Assistant"]] = relationship(
        "Assistant",
        back_populates="class_",
    )
    lecture_videos = relationship("LectureVideo", back_populates="class_")
    lecture_slide_decks = relationship("LectureSlideDeck", back_populates="class_")
    term = Column(String)
    api_key = Column(String, nullable=True)
    api_key_id = Column(Integer, ForeignKey("api_keys.id"), nullable=True)
    api_key_obj = relationship("APIKey", back_populates="classes")
    feature_credentials: Mapped[List["ClassCredential"]] = relationship(
        "ClassCredential",
        back_populates="class_",
        cascade="all, delete-orphan",
    )
    private = Column(Boolean, default=False)
    lms_status = Column(SQLEnum(schemas.LMSStatus), default=schemas.LMSStatus.NONE)
    lms_tenant = Column(String, nullable=True)
    lms_type = Column(SQLEnum(schemas.LMSType), nullable=True)
    lms_class_id = Column(Integer, ForeignKey("lms_classes.id"), nullable=True)
    lms_class = relationship("LMSClass", back_populates="classes")
    lti_classes = relationship("LTIClass", back_populates="class_")
    lms_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    lms_user = relationship("User", back_populates="lms_syncs")
    lms_course_id = Column(Integer, nullable=True)
    lms_access_token = Column(String, nullable=True)
    lms_refresh_token = Column(String, nullable=True)
    lms_expires_in = Column(Integer, nullable=True)
    lms_token_added_at = Column(DateTime(timezone=True), nullable=True)
    lms_last_synced = Column(DateTime(timezone=True), nullable=True)
    any_can_create_assistant = Column(Boolean, default=False)
    any_can_publish_assistant = Column(Boolean, default=False)
    any_can_share_assistant = Column(Boolean, default=False)
    any_can_publish_thread = Column(Boolean, default=False)
    any_can_upload_class_file = Column(Boolean, default=False)
    archived = Column(DateTime(timezone=True), nullable=True)
    users: Mapped[List["UserClassRole"]] = relationship(
        "UserClassRole",
        back_populates="class_",
    )
    files = relationship(
        "File",
        secondary=file_class_association,
        back_populates="classes",
    )
    threads = relationship("Thread", back_populates="class_")
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(DateTime(timezone=True), index=True, onupdate=func.now())
    last_rate_limited_at = Column(DateTime(timezone=True), nullable=True)
    last_summary_sent_at = Column(DateTime(timezone=True), nullable=True)

    @classmethod
    async def get_members(
        cls,
        session: AsyncSession,
        id_: int,
        limit: int = 10,
        offset: int = 0,
        search: str = "",
    ) -> AsyncGenerator["UserClassRole", None]:
        condition = UserClassRole.class_id == int(id_)
        if search:
            condition = and_(condition, User.email.ilike(f"%{search}%"))
        stmt = (
            select(UserClassRole)
            .join(User)
            .options(joinedload(UserClassRole.user))
            .where(condition)
            .order_by(User.email)
            .limit(limit)
            .offset(offset)
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.UserClassRole

    @classmethod
    async def get_member_count(
        cls,
        session: AsyncSession,
        id_: int,
        search: str = "",
    ) -> int:
        condition = UserClassRole.class_id == int(id_)
        if search:
            condition = and_(condition, User.email.ilike(f"%{search}%"))
        stmt = (
            select(func.count()).select_from(UserClassRole).join(User).where(condition)
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_api_key(cls, session: AsyncSession, id_: int) -> "Class":
        stmt = (
            select(Class)
            .options(joinedload(Class.api_key_obj))
            .where(Class.id == int(id_))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_api_key_with_feature_credentials(
        cls, session: AsyncSession, id_: int
    ) -> "Class | None":
        stmt = (
            select(Class)
            .options(joinedload(Class.api_key_obj))
            .options(
                joinedload(Class.feature_credentials).joinedload(
                    ClassCredential.api_key_obj
                )
            )
            .where(Class.id == int(id_))
        )
        result = await session.execute(stmt)
        return result.unique().scalar_one_or_none()

    @classmethod
    async def has_any_api_key(cls, session: AsyncSession, id_: int) -> bool:
        stmt = select(Class.api_key_id, Class.api_key).where(Class.id == int(id_))
        row = (await session.execute(stmt)).one_or_none()
        if row is None:
            return False
        return bool(row.api_key_id or row.api_key)

    @classmethod
    async def get_ai_provider(
        cls, session: AsyncSession, id_: int
    ) -> schemas.AIProvider | None:
        stmt = (
            select(APIKey.provider, Class.api_key)
            .select_from(Class)
            .outerjoin(APIKey, Class.api_key_id == APIKey.id)
            .where(Class.id == int(id_))
        )
        row = (await session.execute(stmt)).one_or_none()
        if row is None:
            return None
        if row.provider is not None:
            try:
                return schemas.AIProvider(row.provider)
            except ValueError:
                return None
        if row.api_key:
            return schemas.AIProvider.OPENAI
        return None

    @classmethod
    async def update_api_key(
        cls,
        session: AsyncSession,
        id_: int,
        api_key: str,
        provider: str,
        endpoint: str | None,
        api_version: str | None,
        region: str | None,
        available_as_default: bool,
    ) -> "APIKey":
        api_key_obj = await APIKey.create_or_update(
            session,
            api_key=api_key,
            provider=provider,
            endpoint=endpoint,
            api_version=api_version,
            region=region,
            available_as_default=available_as_default,
        )

        stmt = (
            update(Class).where(Class.id == int(id_)).values(api_key_id=api_key_obj.id)
        )
        await session.execute(stmt)
        return api_key_obj

    @classmethod
    async def update_api_key_by_id(
        cls,
        session: AsyncSession,
        id_: int,
        api_key_id: int,
    ) -> "APIKey | None":
        api_key_obj = await APIKey.get_by_id(session, api_key_id)
        if api_key_obj is None or not api_key_obj.available_as_default:
            return None
        stmt = (
            update(Class).where(Class.id == int(id_)).values(api_key_id=api_key_obj.id)
        )
        await session.execute(stmt)
        return api_key_obj

    @classmethod
    async def create(
        cls, session: AsyncSession, inst_id: int, data: schemas.CreateClass
    ) -> "Class":
        class_ = Class(institution_id=inst_id, **data.model_dump())
        session.add(class_)
        await session.flush()
        await session.refresh(class_)
        await class_.awaitable_attrs.institution
        return class_

    @classmethod
    async def update(
        cls, session: AsyncSession, id_: int, data: schemas.UpdateClass
    ) -> "Class":
        update_data = data.model_dump(exclude_none=True)
        if "archived" in data.model_fields_set and data.archived is None:
            update_data["archived"] = None

        # Fetch the current state of the record
        existing_class = await cls.get_by_id(session, id_)

        if not existing_class:
            raise ValueError("Update failed: Group not found.")

        # If `private` is being updated to False, ensure it is currently public
        if (
            "private" in update_data
            and update_data["private"] is False
            and existing_class.private is True
        ):
            raise ValueError("Update failed: Cannot change a private group to public.")

        if (
            "private" in update_data
            and update_data["private"] is True
            and existing_class.private is False
        ):
            # If changing to private, ensure no assistants are set to record user information
            await Assistant.update_all_assistants_private_class(session, id_)

        # Proceed with the update
        stmt = update(Class).where(Class.id == int(id_)).values(**update_data)
        await session.execute(stmt)

        return await cls.get_by_id(session, id_)

    @classmethod
    async def transfer_institution(
        cls, session: AsyncSession, id_: int, new_institution_id: int
    ) -> tuple["Class", int | None]:
        class_obj = await cls.get_by_id(session, id_)
        if not class_obj:
            raise ValueError("Transfer failed: Group not found.")

        current_institution_id = class_obj.institution_id
        if current_institution_id == new_institution_id:
            return class_obj, current_institution_id

        new_institution = await Institution.get_by_id(session, new_institution_id)
        if not new_institution:
            raise ValueError("Transfer failed: Target institution not found.")

        stmt = (
            update(Class)
            .where(Class.id == int(id_))
            .values(institution_id=new_institution_id)
        )
        await session.execute(stmt)
        await session.flush()

        updated_class = await cls.get_by_id(session, id_)
        return updated_class, current_institution_id

    @classmethod
    async def get_by_institution(
        cls, session: AsyncSession, institution_id: int
    ) -> List["Class"]:
        stmt = (
            select(Class)
            .options(joinedload(Class.institution))
            .options(joinedload(Class.lms_user))
            .where(Class.institution_id == int(institution_id))
        )
        result = await session.execute(stmt)
        return [row.Class for row in result]

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id_: int) -> "Class":
        stmt = (
            select(Class)
            .options(joinedload(Class.institution))
            .options(joinedload(Class.lms_user))
            .options(joinedload(Class.lms_class))
            .options(joinedload(Class.api_key_obj))
            .where(Class.id == int(id_))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_ids(
        cls,
        session: AsyncSession,
        ids: List[int],
        exclude_private: bool = False,
        with_api_key: bool = False,
    ) -> AsyncGenerator["Class", None]:
        if not ids:
            return

        conditions = [Class.id.in_(ids)]
        if exclude_private:
            conditions.append(Class.private.is_(False))
        if with_api_key:
            conditions.append(
                or_(Class.api_key_id.isnot(None), Class.api_key.isnot(None))
            )
        stmt = select(Class).where(and_(*conditions))
        result = await session.execute(stmt)
        for row in result:
            yield row.Class

    @classmethod
    async def get_all_by_id(
        cls, session: AsyncSession, ids: list[int]
    ) -> list["Class"]:
        if not ids:
            return []
        stmt = (
            select(Class)
            .options(joinedload(Class.institution))
            .options(joinedload(Class.lms_user))
            .options(joinedload(Class.lms_class))
            .where(Class.id.in_(ids))
        )
        result = await session.execute(stmt)
        return [row.Class for row in result]

    @classmethod
    async def get_all_by_id_simple(
        cls, session: AsyncSession, ids: list[int]
    ) -> list["Class"]:
        if not ids:
            return []
        stmt = (
            select(Class)
            .options(joinedload(Class.institution))
            .where(Class.id.in_(ids))
        )
        result = await session.execute(stmt)
        return [row.Class for row in result]

    @classmethod
    async def update_lms_token(
        cls,
        session: AsyncSession,
        class_id: int,
        access_token: str,
        expires_in: int,
        refresh_token: str | None = None,
        user_id: int | None = None,
        refresh: bool = False,
        lms_tenant: str | None = None,
        lms_type: schemas.LMSType | None = None,
    ) -> None:
        """Update LMS authentication token. When refreshed, there's no need to provide a new refresh token; the same one can be reused."""
        stmt = (
            update(Class)
            .where(Class.id == class_id)
            .values(
                lms_access_token=access_token,
                lms_refresh_token=refresh_token
                if not refresh
                else Class.lms_refresh_token,
                lms_user_id=user_id if not refresh else Class.lms_user_id,
                lms_expires_in=expires_in,
                lms_status=schemas.LMSStatus.AUTHORIZED
                if not refresh
                else Class.lms_status,
                lms_token_added_at=func.now(),
                lms_tenant=lms_tenant if lms_tenant is not None else Class.lms_tenant,
                lms_type=lms_type if lms_type is not None else Class.lms_type,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def mark_lms_sync_error(
        cls,
        session: AsyncSession,
        class_id: int,
    ) -> None:
        """Mark LMS class connection as errored out so user can be prompted to reauthenticate."""
        stmt = (
            update(Class)
            .where(Class.id == class_id)
            .values(lms_status=schemas.LMSStatus.ERROR)
        )
        await session.execute(stmt)

    @classmethod
    async def get_lms_token(
        cls, session: AsyncSession, class_id: int
    ) -> schemas.CanvasStoredAccessToken:
        """Return LMS token with DB time."""
        stmt = select(
            Class.lms_user_id,
            Class.lms_access_token,
            Class.lms_refresh_token,
            Class.lms_expires_in,
            Class.lms_token_added_at,
            func.now(),
        ).where(Class.id == class_id)
        response = await session.execute(stmt)
        result = response.first()
        return schemas.CanvasStoredAccessToken(
            user_id=result[0],
            access_token=result[1],
            refresh_token=result[2],
            expires_in=result[3],
            token_added_at=result[4],
            now=result[5],
        )

    @classmethod
    async def get_lms_course_id(
        cls, session: AsyncSession, class_id: int
    ) -> tuple["Class", datetime]:
        """Return LMS course ID with DB time."""
        stmt = (
            select(Class, func.now())
            .outerjoin(Class.lms_class)
            .options(contains_eager(Class.lms_class).load_only(LMSClass.lms_id))
            .where(Class.id == class_id)
        )
        result = await session.execute(stmt)
        return result.first()

    @classmethod
    async def dismiss_lms_sync(cls, session: AsyncSession, class_id: int) -> None:
        """Mark that a user has dismissed the LMS sync alert. Do not display moving forward."""
        stmt = (
            update(Class)
            .where(Class.id == class_id)
            .values(
                lms_status=schemas.LMSStatus.DISMISSED,
                lms_course_id=None,
                lms_access_token=None,
                lms_refresh_token=None,
                lms_expires_in=None,
                lms_token_added_at=None,
                lms_last_synced=None,
                lms_user_id=None,
                lms_tenant=None,
                lms_type=None,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def enable_lms_sync(cls, session: AsyncSession, class_id: int) -> None:
        """Mark that a user has re-enabled LMS Sync."""
        stmt = (
            update(Class)
            .where(Class.id == class_id)
            .values(lms_status=schemas.LMSStatus.NONE)
        )
        await session.execute(stmt)

    @classmethod
    async def update_lms_class(
        cls,
        session: AsyncSession,
        class_id: int,
        lms_id: int,
        tenant: str,
        lms_type: schemas.LMSType,
    ) -> None:
        """Update the LMS linked Class ID."""
        stmt = select(Class).where(Class.id == class_id)
        class_instance = await session.scalar(stmt)

        if class_instance.lms_class_id and class_instance.lms_class_id != lms_id:
            old_lms_id = class_instance.lms_class_id
            class_instance.lms_class_id = lms_id
            class_instance.lms_last_synced = None
            await LMSClass.delete_if_unused(session, old_lms_id)
        else:
            class_instance.lms_class_id = lms_id

        class_instance.lms_status = schemas.LMSStatus.LINKED
        class_instance.lms_tenant = tenant
        class_instance.lms_type = lms_type
        await session.flush()

    @classmethod
    async def update_last_synced(
        cls,
        session: AsyncSession,
        class_id: int,
    ) -> None:
        """Update the timestamp of when the class' roster was synced with LMS."""
        stmt = (
            update(Class)
            .where(Class.id == class_id)
            .values(lms_last_synced=func.now(), updated=Class.updated)
        )
        await session.execute(stmt)

    @classmethod
    async def get_linked_courses_with_no_tenant_info(
        cls,
        session: AsyncSession,
    ) -> AsyncGenerator["Class", None]:
        """Return linked courses with no tenant information."""
        stmt = select(Class).where(
            and_(
                Class.lms_status != schemas.LMSStatus.NONE,
                Class.lms_tenant.is_(None),
            )
        )
        result = await session.execute(stmt)
        for row in result.scalars():
            yield row

    @classmethod
    async def get_linked_courses_with_no_lms_type_info(
        cls,
        session: AsyncSession,
    ) -> AsyncGenerator["Class", None]:
        """Return linked courses with no LMS type information."""
        stmt = select(Class).where(
            and_(
                Class.lms_status != schemas.LMSStatus.NONE,
                Class.lms_type.is_(None),
            )
        )
        result = await session.execute(stmt)
        for row in result.scalars():
            yield row

    @classmethod
    async def get_all_to_sync(
        cls,
        session: AsyncSession,
        lms_tenant: str,
        lms_type: schemas.LMSType,
        sync_classes_with_error_status: bool = False,
    ) -> AsyncGenerator["Class", None]:
        """
        For syncing CRON job: Get all classes with an active
        LMS-linked class under a specific tenant.
        """
        lms_status_condition = (
            or_(
                Class.lms_status == schemas.LMSStatus.LINKED,
                Class.lms_status == schemas.LMSStatus.ERROR,
            )
            if sync_classes_with_error_status
            else Class.lms_status == schemas.LMSStatus.LINKED
        )
        stmt = (
            select(Class)
            .outerjoin(Class.lms_class)
            .options(
                contains_eager(Class.lms_class).load_only(
                    LMSClass.lms_tenant, LMSClass.lms_type
                )
            )
            .where(
                and_(
                    Class.lms_class_id is not None,
                    LMSClass.lms_tenant == lms_tenant,
                    LMSClass.lms_type == lms_type,
                    lms_status_condition,
                )
            )
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.Class

    @classmethod
    async def remove_lms_sync(
        cls,
        session: AsyncSession,
        id_: int,
        lms_tenant: str,
        lms_type: schemas.LMSType,
        keep_users: bool = True,
        kill_connection: bool = False,
    ) -> list[int]:
        """Remove linked LMS class connection."""
        stmt = select(Class).where(Class.id == id_)
        class_instance = await session.scalar(stmt)

        if class_instance.lms_class_id:
            old_lms_class_id = class_instance.lms_class_id
            class_instance.lms_class_id = None
            class_instance.lms_status = schemas.LMSStatus.AUTHORIZED
            class_instance.lms_last_synced = None
            await LMSClass.delete_if_unused(session, old_lms_class_id)

        # Remove class AND LMS account connection
        if kill_connection:
            class_instance.lms_access_token = None
            class_instance.lms_refresh_token = None
            class_instance.lms_expires_in = None
            class_instance.lms_token_added_at = None
            class_instance.lms_status = schemas.LMSStatus.NONE
            class_instance.lms_tenant = None
            class_instance.lms_type = None
            class_instance.lms_user_id = None

        user_ids = []
        if not keep_users:
            stmt_ = select(UserClassRole).where(
                and_(
                    UserClassRole.class_id == id_,
                    UserClassRole.lms_tenant == lms_tenant,
                    UserClassRole.lms_type == lms_type,
                )
            )
            result = await session.execute(stmt_)
            users = result.scalars().all()
            user_ids = [user.user_id for user in users]

            for user in users:
                await session.delete(user)
            await session.flush()
        else:
            stmt = (
                update(UserClassRole)
                .where(
                    and_(
                        UserClassRole.class_id == id_,
                        UserClassRole.lms_tenant == lms_tenant,
                        UserClassRole.lms_type == lms_type,
                    )
                )
                .values(lms_type=None, lms_tenant=None)
            )
            await session.execute(stmt)

        return user_ids

    @classmethod
    async def log_rate_limit_error(cls, session: AsyncSession, class_id: str) -> None:
        """Log the time of the last rate limit error."""
        stmt = (
            update(Class)
            .where(Class.id == int(class_id))
            .values(last_rate_limited_at=func.now())
        )
        await session.execute(stmt)

    @classmethod
    async def clear_rate_limit_logs(
        cls,
        session: AsyncSession,
        after: DateTime | None = None,
        before: DateTime | None = None,
    ) -> None:
        """Clear rate limit logs for classes."""
        conditions: list[BinaryExpression[bool]] = []
        conditions.append(Class.last_rate_limited_at.isnot(None))
        if after:
            conditions.append(Class.last_rate_limited_at > after)
        if before:
            conditions.append(Class.last_rate_limited_at < before)

        stmt = update(Class).where(and_(*conditions)).values(last_rate_limited_at=None)
        await session.execute(stmt)

    @classmethod
    async def get_all_classes_to_summarize(
        cls, session: AsyncSession, before: datetime | None = None
    ) -> AsyncGenerator["Class", None]:
        """Get all classes that need summarization."""
        conditions = [
            Class.private.is_(False),
            or_(
                Class.api_key_id.isnot(None),
                Class.api_key.isnot(None),
            ),
        ]
        if before:
            conditions.append(
                or_(
                    Class.last_summary_sent_at < before,
                    Class.last_summary_sent_at.is_(None),
                ),
            )
        stmt = select(Class).where(and_(*conditions))
        result = await session.execute(stmt)

        for row in result:
            yield row.Class

    @classmethod
    async def get_all_classes_with_api_keys(
        cls, session: AsyncSession, before: datetime | None = None
    ) -> AsyncGenerator["Class", None]:
        """Get all classes that have API keys."""
        stmt = select(Class).where(
            or_(
                Class.api_key_id.isnot(None),
                Class.api_key.isnot(None),
            )
        )
        result = await session.execute(stmt)

        for row in result:
            yield row.Class

    async def delete(self, session: AsyncSession) -> None:
        self.institution = None
        stmt = delete(Class).where(Class.id == self.id)
        await session.execute(stmt)

    @classmethod
    async def get_all_by_lms_course_id(
        cls, session: AsyncSession, lms_course_id: int
    ) -> list["Class"]:
        """Get all classes by LMS course ID."""
        stmt = select(Class).where(Class.lms_course_id == lms_course_id)
        result = await session.execute(stmt)
        return [row.Class for row in result]


class ClassCredential(Base):
    __tablename__ = "class_credentials"
    __table_args__ = (
        UniqueConstraint("class_id", "purpose", name="_class_purpose_credential_uc"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    class_id: Mapped[int] = mapped_column(
        ForeignKey("classes.id", ondelete="CASCADE"),
        nullable=False,
    )
    purpose: Mapped[schemas.ClassCredentialPurpose] = mapped_column(
        SQLEnum(schemas.ClassCredentialPurpose),
        nullable=False,
    )
    api_key_id: Mapped[int] = mapped_column(
        ForeignKey("api_keys.id"),
        nullable=False,
    )
    created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    class_: Mapped["Class"] = relationship(
        "Class", back_populates="feature_credentials"
    )
    api_key_obj: Mapped["APIKey"] = relationship(
        "APIKey",
        back_populates="class_credentials",
    )

    @classmethod
    async def get_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> list["ClassCredential"]:
        stmt = (
            select(ClassCredential)
            .options(joinedload(ClassCredential.api_key_obj))
            .where(ClassCredential.class_id == int(class_id))
        )
        result = await session.execute(stmt)
        return [row.ClassCredential for row in result]

    @classmethod
    async def get_configured_purposes_by_class_id(
        cls,
        session: AsyncSession,
        class_id: int,
        purposes: Sequence[schemas.ClassCredentialPurpose],
    ) -> set[schemas.ClassCredentialPurpose]:
        if not purposes:
            return set()
        stmt = select(ClassCredential.purpose).where(
            ClassCredential.class_id == int(class_id),
            ClassCredential.purpose.in_(list(purposes)),
        )
        return set((await session.scalars(stmt)).all())

    @classmethod
    async def get_by_class_id_and_purpose(
        cls,
        session: AsyncSession,
        class_id: int,
        purpose: schemas.ClassCredentialPurpose,
    ) -> "ClassCredential | None":
        stmt = (
            select(ClassCredential)
            .options(joinedload(ClassCredential.api_key_obj))
            .where(
                ClassCredential.class_id == int(class_id),
                ClassCredential.purpose == purpose,
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        class_id: int,
        purpose: schemas.ClassCredentialPurpose,
        api_key: str,
        provider: schemas.ClassCredentialProvider,
    ) -> "ClassCredential":
        async with session.begin_nested():
            api_key_obj = await APIKey.create_or_update(
                session,
                api_key=api_key,
                provider=provider.value,
            )
            stmt = (
                _get_upsert_stmt(session)(ClassCredential)
                .values(
                    class_id=int(class_id),
                    purpose=purpose,
                    api_key_id=api_key_obj.id,
                )
                .on_conflict_do_nothing(
                    index_elements=[ClassCredential.class_id, ClassCredential.purpose],
                )
                .returning(ClassCredential)
            )
            credential = await session.scalar(stmt)
            if credential is None:
                raise ClassCredentialAlreadyExistsError(
                    "Credential already exists for this purpose and cannot be changed."
                )
        await session.refresh(credential)
        await credential.awaitable_attrs.api_key_obj
        return credential

    @classmethod
    async def create_from_api_key_id(
        cls,
        session: AsyncSession,
        class_id: int,
        purpose: schemas.ClassCredentialPurpose,
        api_key_id: int,
    ) -> "ClassCredential | None":
        api_key_obj = await APIKey.get_by_id(session, api_key_id)
        if api_key_obj is None or not api_key_obj.available_as_default:
            return None
        async with session.begin_nested():
            stmt = (
                _get_upsert_stmt(session)(ClassCredential)
                .values(
                    class_id=int(class_id),
                    purpose=purpose,
                    api_key_id=api_key_obj.id,
                )
                .on_conflict_do_nothing(
                    index_elements=[ClassCredential.class_id, ClassCredential.purpose],
                )
                .returning(ClassCredential)
            )
            credential = await session.scalar(stmt)
            if credential is None:
                raise ClassCredentialAlreadyExistsError(
                    "Credential already exists for this purpose and cannot be changed."
                )
        await session.refresh(credential)
        await credential.awaitable_attrs.api_key_obj
        return credential


class CodeInterpreterCall(Base):
    __tablename__ = "code_interpreter_calls"

    id = Column(Integer, primary_key=True)
    version = Column(Integer, default=2)
    run_id = Column(String)
    step_id = Column(String, unique=True)
    thread_id = Column(Integer, ForeignKey("threads.id", ondelete="CASCADE"))
    thread = relationship(
        "Thread", back_populates="code_interpreter_calls", uselist=False
    )
    created_at = Column(Integer, index=True)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(
        cls, session: AsyncSession, data: dict, thread_obj_id: int | None = None
    ) -> None:
        data["thread_id"] = (
            thread_obj_id
            if thread_obj_id
            else await Thread.get_id_by_thread_id(session, data["thread_id"])
        )
        stmt = (
            _get_upsert_stmt(session)(CodeInterpreterCall)
            .values(
                **data,
            )
            .on_conflict_do_nothing(
                index_elements=["step_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def get_calls(
        cls,
        session: AsyncSession,
        thread_id: int,
        after: int,
        before: int | None = None,
    ) -> AsyncGenerator["CodeInterpreterCall", None]:
        conditions = [
            CodeInterpreterCall.thread_id == thread_id,
            CodeInterpreterCall.created_at >= after,
        ]
        if before:
            conditions.append(CodeInterpreterCall.created_at <= before)
        stmt = select(CodeInterpreterCall).where(and_(*conditions))
        result = await session.execute(stmt)
        for row in result:
            yield row.CodeInterpreterCall

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "CodeInterpreterCall | None":
        stmt = select(CodeInterpreterCall).where(CodeInterpreterCall.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_step_id(
        cls, session: AsyncSession, thread_id: int, step_id: str
    ) -> "CodeInterpreterCall | None":
        stmt = select(CodeInterpreterCall).where(
            and_(
                CodeInterpreterCall.thread_id == thread_id,
                CodeInterpreterCall.step_id == step_id,
            )
        )
        return await session.scalar(stmt)


class VoiceModeRecording(Base):
    __tablename__ = "voice_mode_recordings"

    id = Column(Integer, primary_key=True)
    thread_id = Column(Integer, ForeignKey("threads.id", ondelete="CASCADE"))
    thread = relationship(
        "Thread", back_populates="voice_mode_recording", uselist=False
    )
    recording_id = Column(String, unique=True)
    duration = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "VoiceModeRecording":
        recording = VoiceModeRecording(**data)
        session.add(recording)
        await session.flush()
        return recording

    @classmethod
    async def create_or_replace_for_thread(
        cls, session: AsyncSession, data: dict
    ) -> tuple["VoiceModeRecording", str | None]:
        await session.scalar(
            select(Thread.id).where(Thread.id == data["thread_id"]).with_for_update()
        )

        stmt = (
            select(VoiceModeRecording)
            .where(VoiceModeRecording.thread_id == data["thread_id"])
            .order_by(
                VoiceModeRecording.created_at.desc(),
                VoiceModeRecording.id.desc(),
            )
            .with_for_update()
            .limit(1)
        )
        existing_recording = await session.scalar(stmt)
        if existing_recording:
            previous_recording_id = existing_recording.recording_id
            existing_recording.recording_id = data["recording_id"]
            existing_recording.duration = data["duration"]
            session.add(existing_recording)
            await session.flush()
            return existing_recording, previous_recording_id

        recording = await cls.create(session, data)
        return recording, None

    @classmethod
    async def delete(cls, session: AsyncSession, id_: int) -> None:
        stmt = delete(VoiceModeRecording).where(VoiceModeRecording.id == id_)
        await session.execute(stmt)

    @classmethod
    async def get_all_gen(
        cls, session: AsyncSession
    ) -> AsyncGenerator["VoiceModeRecording", None]:
        # Select all recordings
        # Load thread relationship eagerly
        # In threads, load the full class_ relationship eagerly
        stmt = select(VoiceModeRecording).options(
            joinedload(VoiceModeRecording.thread).joinedload(Thread.class_)
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.VoiceModeRecording


class ExternalPrincipal(Base):
    __tablename__ = "external_principals"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "subject", name="uq_external_principals_client_subject"
        ),
    )

    id = Column(Integer, primary_key=True)
    client_id = Column(String, nullable=False)
    subject = Column(String, nullable=False)
    tier = Column(SQLEnum(schemas.ExternalPrincipalTier), nullable=False)
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def get_or_create(
        cls,
        session: AsyncSession,
        client_id: str,
        subject: str,
        tier: schemas.ExternalPrincipalTier,
    ) -> "ExternalPrincipal":
        stmt = (
            _get_upsert_stmt(session)(ExternalPrincipal)
            .values(client_id=client_id, subject=subject, tier=tier)
            .on_conflict_do_nothing(index_elements=["client_id", "subject"])
        )
        await session.execute(stmt)
        return await session.scalar(
            select(ExternalPrincipal).where(
                ExternalPrincipal.client_id == client_id,
                ExternalPrincipal.subject == subject,
            )
        )


class OpenAccessUsage(Base):
    __tablename__ = "open_access_usage"

    id = Column(Integer, primary_key=True)
    created = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    principal_id = Column(
        Integer,
        ForeignKey("external_principals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tier = Column(SQLEnum(schemas.ExternalPrincipalTier), nullable=False)
    assistant_id = Column(Integer, nullable=True)
    model = Column(String, nullable=True)
    service_tier = Column(String, nullable=True)
    status = Column(String, nullable=True)
    metered = Column(Boolean, nullable=False, default=True)
    input_tokens = Column(Integer, nullable=False, default=0)
    cached_input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    tts_model = Column(String, nullable=True)
    tts_characters = Column(Integer, nullable=False, default=0)


class OpenAccessSignup(Base):
    __tablename__ = "open_access_signups"

    id = Column(Integer, primary_key=True)
    created = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class AnonymousSession(Base):
    __tablename__ = "anonymous_sessions"

    id = Column(Integer, primary_key=True)
    safety_identifier_uuid = Column(
        String, nullable=True, default=lambda: str(uuid.uuid4())
    )
    session_token = Column(String, unique=True, nullable=False)
    thread_id = Column(
        Integer, ForeignKey("threads.id", ondelete="cascade"), nullable=True
    )
    thread = relationship("Thread", back_populates="anonymous_sessions", uselist=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="cascade"), nullable=True)
    user = relationship("User", back_populates="anonymous_sessions", uselist=False)
    external_principal_id = Column(
        Integer,
        ForeignKey("external_principals.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    files = relationship(
        "File",
        back_populates="anonymous_session",
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        session_token: str,
        thread_id: int | None = None,
        user_id: int | None = None,
    ) -> "AnonymousSession":
        session_obj = AnonymousSession(
            session_token=session_token,
            thread_id=thread_id,
            user_id=user_id,
        )
        session.add(session_obj)
        await session.flush()

        stmt = (
            select(AnonymousSession)
            .where(AnonymousSession.id == session_obj.id)
            .options(
                joinedload(AnonymousSession.user),
            )
        )

        result = await session.execute(stmt)
        return result.scalars().first()

    @classmethod
    async def get_by_link_id(
        cls, session: AsyncSession, link_id: int
    ) -> list["AnonymousSession"]:
        stmt = (
            select(AnonymousSession).join(User).where(User.anonymous_link_id == link_id)
        )
        return list(await session.scalars(stmt))


class MCPServerTool(Base):
    __tablename__ = "mcp_server_tools"

    id = Column(Integer, primary_key=True)
    display_name = Column(String, nullable=False)
    server_url = Column(String, nullable=False)
    server_label = Column(String, nullable=False, unique=True, index=True)
    headers = Column(String, nullable=True)
    authorization_token = Column(String, nullable=True)
    description = Column(String, nullable=True)
    enabled = Column(Boolean, server_default="true", nullable=False)
    created_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    def generate_server_label(cls, prefix: str = "srv") -> str:
        """
        Generate an opaque, non-inferable, URL-safe server label.

        Example:
            srv_QL82uAYjbes9RsCkQKJ3mL5Y
        """
        token = (
            base64.urlsafe_b64encode(
                secrets.token_bytes(18)  # 144 bits entropy
            )
            .rstrip(b"=")
            .decode("ascii")
        )

        return f"{prefix}_{token}"

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "MCPServerTool":
        data["server_label"] = cls.generate_server_label()
        server_tool = MCPServerTool(**data)
        session.add(server_tool)
        await session.flush()
        await session.refresh(server_tool)
        return server_tool

    @classmethod
    async def get_by_labels(
        cls, session: AsyncSession, labels: list[str]
    ) -> list["MCPServerTool"]:
        """Get MCP servers by their server_label identifiers"""
        if not labels:
            return []
        result = await session.execute(select(cls).where(cls.server_label.in_(labels)))
        return list(result.scalars().all())

    @classmethod
    async def get_by_label(
        cls, session: AsyncSession, label: str
    ) -> "MCPServerTool | None":
        """Get single MCP server by server_label"""
        result = await session.execute(select(cls).where(cls.server_label == label))
        return result.scalar_one_or_none()

    @classmethod
    async def get_for_assistant(
        cls, session: AsyncSession, assistant_id: int
    ) -> list["MCPServerTool"]:
        """Get MCP servers configured for an assistant."""
        assoc = mcp_server_tool_assistant_association
        stmt = (
            select(cls)
            .join(assoc, assoc.c.mcp_server_tool_id == cls.id)
            .where(assoc.c.assistant_id == assistant_id)
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())


class MCPListToolsTool(Base):
    __tablename__ = "mcp_list_tools_tools"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)
    input_schema = Column(String, nullable=True)
    annotations = Column(String, nullable=True)
    mcp_server_tool_id = Column(
        Integer, ForeignKey("mcp_server_tools.id", ondelete="SET NULL"), nullable=True
    )

    tool_call_id = Column(
        Integer, ForeignKey("tool_calls.id", ondelete="CASCADE"), nullable=False
    )
    tool_call = relationship(
        "ToolCall", back_populates="mcp_tools_listed", uselist=False
    )

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> None:
        tool = MCPListToolsTool(**_sanitize_str_fields(data))
        session.add(tool)
        await session.flush()


class Annotation(Base):
    __tablename__ = "annotations"

    id = Column(Integer, primary_key=True)
    type = Column(SQLEnum(schemas.AnnotationType), nullable=False)

    message_part_id = Column(
        Integer, ForeignKey("message_parts.id", ondelete="CASCADE"), nullable=False
    )
    message_part = relationship(
        "MessagePart", back_populates="annotations", uselist=False
    )
    annotation_index = Column(Integer, nullable=False)

    file_id = Column(String, nullable=True)
    file_object_id = Column(
        Integer, ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )

    vision_file_id = Column(String, nullable=True)
    vision_file_object_id = Column(
        Integer, ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )

    container_id = Column(String, nullable=True)

    filename = Column(String, nullable=True)
    title = Column(String, nullable=True)
    url = Column(String, nullable=True)
    text = Column(String, nullable=True)

    index = Column(Integer, nullable=True)
    start_index = Column(Integer, nullable=True)
    end_index = Column(Integer, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> None:
        annotation = Annotation(**_sanitize_str_fields(data))
        session.add(annotation)
        await session.flush()


class WebSearchCallSearchSource(Base):
    __tablename__ = "web_search_call_search_sources"

    id = Column(Integer, primary_key=True)

    web_search_call_action_id = Column(
        Integer,
        ForeignKey("web_search_call_actions.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_search_call_action = relationship(
        "WebSearchCallAction", back_populates="sources", uselist=False
    )
    tool_call_id = Column(
        Integer, ForeignKey("tool_calls.id", ondelete="CASCADE"), nullable=False
    )

    url = Column(String, nullable=True)
    name = Column(String, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> None:
        source = cls(**_sanitize_str_fields(data))
        session.add(source)
        await session.flush()


class WebSearchCallAction(Base):
    __tablename__ = "web_search_call_actions"

    id = Column(Integer, primary_key=True)

    type = Column(SQLEnum(schemas.WebSearchActionType), nullable=False)

    tool_call_id = Column(
        Integer, ForeignKey("tool_calls.id", ondelete="CASCADE"), nullable=False
    )
    tool_call = relationship(
        "ToolCall", back_populates="web_search_actions", uselist=False
    )

    query = Column(String, nullable=True)
    url = Column(String, nullable=True)
    pattern = Column(String, nullable=True)

    sources = relationship(
        "WebSearchCallSearchSource",
        back_populates="web_search_call_action",
    )

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "WebSearchCallAction":
        result = cls(**_sanitize_str_fields(data))
        session.add(result)
        await session.flush()
        return result


class FileSearchCallResult(Base):
    __tablename__ = "file_search_call_results"

    id = Column(Integer, primary_key=True)

    attributes = Column(String, nullable=True)
    file_id = Column(String, nullable=True)
    file_object_id = Column(
        Integer, ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    filename = Column(String, nullable=True)

    tool_call_id = Column(
        Integer, ForeignKey("tool_calls.id", ondelete="CASCADE"), nullable=False
    )
    tool_call = relationship("ToolCall", back_populates="results", uselist=False)

    score = Column(Float, nullable=True)
    text = Column(String, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> None:
        result = cls(**_sanitize_str_fields(data))
        session.add(result)
        await session.flush()


class CodeInterpreterCallOutput(Base):
    __tablename__ = "code_interpreter_call_outputs"

    id = Column(Integer, primary_key=True)
    tool_call_id = Column(
        Integer, ForeignKey("tool_calls.id", ondelete="CASCADE"), nullable=False
    )
    tool_call = relationship("ToolCall", back_populates="outputs", uselist=False)

    output_type = Column(SQLEnum(schemas.CodeInterpreterOutputType), nullable=False)
    logs = Column(String, nullable=True)
    url = Column(String, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> None:
        output = cls(**_sanitize_str_fields(data))
        session.add(output)
        await session.flush()


class ToolCall(Base):
    __tablename__ = "tool_calls"

    id = Column(Integer, primary_key=True)
    tool_call_id = Column(String, nullable=False)

    type = Column(SQLEnum(schemas.ToolCallType), nullable=False)
    status = Column(SQLEnum(schemas.ToolCallStatus), nullable=False)

    run_id = Column(Integer, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False)
    run = relationship("Run", back_populates="tool_calls", uselist=False)

    thread_id = Column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    thread = relationship("Thread", back_populates="tool_calls", uselist=False)

    output_index = Column(Integer, nullable=False)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed = Column(DateTime(timezone=True), nullable=True)

    # File Search specific fields
    queries = Column(String, nullable=True)
    results = relationship("FileSearchCallResult", back_populates="tool_call")

    # Code Interpreter specific fields
    code = Column(String, nullable=True)
    container_id = Column(String, nullable=True)
    outputs = relationship(
        "CodeInterpreterCallOutput",
        back_populates="tool_call",
    )

    # Web Search specific fields
    web_search_actions = relationship("WebSearchCallAction", back_populates="tool_call")

    # MCP specific fields
    mcp_server_tool_id = Column(
        Integer, ForeignKey("mcp_server_tools.id", ondelete="SET NULL"), nullable=True
    )
    mcp_server_tool = relationship("MCPServerTool", uselist=False)
    mcp_server_label = Column(String, nullable=True)
    mcp_tool_name = Column(String, nullable=True)
    mcp_arguments = Column(String, nullable=True)
    mcp_output = Column(String, nullable=True)

    error = Column(String, nullable=True)

    mcp_tools_listed = relationship(
        "MCPListToolsTool",
        back_populates="tool_call",
    )

    @classmethod
    async def mark_as_incomplete_batch(
        cls,
        session: AsyncSession,
        ids: list[int],
        only_if_in_progress: bool = False,
    ) -> None:
        """Mark a batch of tool calls as incomplete."""
        if not ids:
            return
        stmt = update(ToolCall).where(ToolCall.id.in_(ids))
        if only_if_in_progress:
            stmt = stmt.where(
                ToolCall.status.in_(
                    [
                        schemas.ToolCallStatus.IN_PROGRESS,
                        schemas.ToolCallStatus.SEARCHING,
                        schemas.ToolCallStatus.INTERPRETING,
                        schemas.ToolCallStatus.CALLING,
                    ]
                )
            )
        stmt = stmt.values(status=schemas.ToolCallStatus.INCOMPLETE)
        await session.execute(stmt)

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "ToolCall":
        """Create a new tool call."""
        tool_call = cls(**_sanitize_str_fields(data))
        session.add(tool_call)
        await session.flush()
        return tool_call

    @classmethod
    async def update_status(
        cls,
        session: AsyncSession,
        id: int,
        status: schemas.ToolCallStatus,
        completed: datetime | None = None,
    ) -> None:
        """Update the status of a tool call."""
        stmt = (
            update(ToolCall)
            .where(ToolCall.id == id)
            .values(status=status, completed=completed)
        )
        await session.execute(stmt)

    @classmethod
    async def add_code_delta(
        cls, session: AsyncSession, id: int, code_delta: str
    ) -> None:
        """Append a code delta to a tool call."""
        code_delta = _strip_nulls(code_delta)
        stmt = (
            update(ToolCall)
            .where(ToolCall.id == id)
            .values(code=ToolCall.code + code_delta)
        )
        await session.execute(stmt)

    @classmethod
    async def add_mcp_arguments_delta(
        cls, session: AsyncSession, id: int, arguments_delta: str
    ) -> None:
        """Append an arguments delta to a tool call."""
        arguments_delta = _strip_nulls(arguments_delta)
        stmt = (
            update(ToolCall)
            .where(ToolCall.id == id)
            .values(
                mcp_arguments=func.coalesce(ToolCall.mcp_arguments, "")
                + arguments_delta
            )
        )
        await session.execute(stmt)

    @classmethod
    async def add_status_queries(
        cls,
        session: AsyncSession,
        id: int,
        status: schemas.ToolCallStatus,
        queries: str,
    ) -> None:
        """Append status queries to a tool call."""
        queries = _strip_nulls(queries)
        stmt = (
            update(ToolCall)
            .where(ToolCall.id == id)
            .values(queries=queries, status=status)
        )
        await session.execute(stmt)

    @classmethod
    async def update_mcp_call(
        cls,
        session: AsyncSession,
        id: int,
        status: schemas.ToolCallStatus | None = None,
        mcp_tool_name: str | None = None,
        mcp_arguments: str | None = None,
        mcp_output: str | None = None,
        error: str | None = None,
    ) -> None:
        """Update the MCP tool call."""
        stmt = (
            update(ToolCall)
            .where(ToolCall.id == id)
            .values(
                status=status if status else ToolCall.status,
                mcp_tool_name=_strip_nulls(mcp_tool_name),
                mcp_arguments=_strip_nulls(mcp_arguments),
                mcp_output=_strip_nulls(mcp_output),
                error=_strip_nulls(error),
            )
        )
        await session.execute(stmt)


class ReasoningSummaryPart(Base):
    __tablename__ = "reasoning_summary_parts"

    id = Column(Integer, primary_key=True)

    reasoning_step_id = Column(
        Integer, ForeignKey("reasoning_steps.id", ondelete="CASCADE"), nullable=False
    )
    reasoning_step = relationship(
        "ReasoningStep", back_populates="summary_parts", uselist=False
    )

    part_index = Column(Integer, nullable=False)

    summary_text = Column(String, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "ReasoningSummaryPart":
        summary_part = cls(**_sanitize_str_fields(data))
        session.add(summary_part)
        await session.flush()
        return summary_part

    @classmethod
    async def add_summary_text_delta(
        cls, session: AsyncSession, id: int, delta: str
    ) -> None:
        """Append a summary text delta to a reasoning summary part."""
        delta = _strip_nulls(delta)
        stmt = (
            update(ReasoningSummaryPart)
            .where(ReasoningSummaryPart.id == id)
            .values(summary_text=ReasoningSummaryPart.summary_text + delta)
        )
        await session.execute(stmt)


class ReasoningContentPart(Base):
    __tablename__ = "reasoning_content_parts"

    id = Column(Integer, primary_key=True)

    reasoning_step_id = Column(
        Integer, ForeignKey("reasoning_steps.id", ondelete="CASCADE"), nullable=False
    )
    reasoning_step = relationship(
        "ReasoningStep", back_populates="content_parts", uselist=False
    )

    part_index = Column(Integer, nullable=False)

    content_text = Column(String, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> None:
        content_part = cls(**_sanitize_str_fields(data))
        session.add(content_part)
        await session.flush()


class ReasoningStep(Base):
    __tablename__ = "reasoning_steps"

    id = Column(Integer, primary_key=True)
    reasoning_id = Column(String, nullable=True)

    run_id = Column(Integer, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False)
    run = relationship("Run", back_populates="reasoning_steps", uselist=False)

    thread_id = Column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    thread = relationship("Thread", back_populates="reasoning_steps", uselist=False)

    output_index = Column(Integer, nullable=False)

    summary_parts = relationship(
        "ReasoningSummaryPart",
        back_populates="reasoning_step",
    )
    content_parts = relationship(
        "ReasoningContentPart",
        back_populates="reasoning_step",
    )
    encrypted_content = Column(String, nullable=True)

    status = Column(SQLEnum(schemas.ReasoningStatus), nullable=False)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed = Column(DateTime(timezone=True), nullable=True)

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "ReasoningStep":
        reasoning_step = cls(**_sanitize_str_fields(data))
        session.add(reasoning_step)
        await session.flush()
        return reasoning_step

    @classmethod
    async def mark_as_incomplete(cls, session: AsyncSession, id: int) -> None:
        """Mark a reasoning step as incomplete."""
        stmt = (
            update(ReasoningStep)
            .where(ReasoningStep.id == id)
            .values(status=schemas.ReasoningStatus.INCOMPLETE)
        )
        await session.execute(stmt)

    @classmethod
    async def mark_status(
        cls,
        session: AsyncSession,
        id: int,
        status: schemas.ReasoningStatus,
        encrypted_content: str | None = None,
    ) -> None:
        """Mark a reasoning step as a specific status."""
        stmt = (
            update(ReasoningStep)
            .where(ReasoningStep.id == id)
            .values(
                status=status,
                encrypted_content=_strip_nulls(encrypted_content)
                if encrypted_content is not None
                else ReasoningStep.encrypted_content,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def update_encrypted_content(
        cls,
        session: AsyncSession,
        reasoning_id: str,
        encrypted_content: str,
    ) -> None:
        """Update the encrypted content of a reasoning step."""
        stmt = (
            update(ReasoningStep)
            .where(ReasoningStep.reasoning_id == reasoning_id)
            .values(encrypted_content=_strip_nulls(encrypted_content))
        )
        await session.execute(stmt)

    @staticmethod
    def format_thought_for(
        created: datetime | None, updated: datetime | None
    ) -> str | None:
        """Return a human readable duration string."""
        if not created or not updated:
            return None
        total_seconds = max((updated - created).total_seconds(), 0)
        if total_seconds < 1:
            return "<1 second"
        units = [
            ("day", 60 * 60 * 24),
            ("hour", 60 * 60),
            ("minute", 60),
            ("second", 1),
        ]
        for unit_name, unit_seconds in units:
            if total_seconds >= unit_seconds or unit_seconds == 1:
                value = int(total_seconds // unit_seconds)
                if unit_seconds == 1:
                    value = int(total_seconds)
                if value == 0:
                    continue
                suffix = unit_name if value == 1 else f"{unit_name}s"
                return f"{value} {suffix}"
        return None

    @property
    def thought_for(self) -> str | None:
        return self.format_thought_for(self.created, self.updated)

    @classmethod
    async def get_timestamps_by_id(
        cls, session: AsyncSession, id_: int
    ) -> tuple[datetime | None, datetime | None]:
        stmt = (
            select(ReasoningStep.created, ReasoningStep.updated)
            .where(ReasoningStep.id == id_)
            .limit(1)
        )
        result = await session.execute(stmt)
        row = result.one_or_none()
        if not row:
            return None, None
        return row[0], row[1]


class MessagePart(Base):
    __tablename__ = "message_parts"

    id = Column(Integer, primary_key=True)
    type = Column(SQLEnum(schemas.MessagePartType), nullable=False)

    message_id = Column(Integer, ForeignKey("messages.id", ondelete="CASCADE"))
    message = relationship("Message", back_populates="content", uselist=False)

    part_index = Column(Integer, nullable=False)

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    text = Column(String, nullable=True)
    input_image_file_id = Column(String, nullable=True)
    input_image_file_object_id = Column(
        Integer, ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    input_image_file = relationship(
        "File",
        back_populates="input_images",
        foreign_keys=[input_image_file_object_id],
        uselist=False,
    )
    input_file_object_id = Column(
        Integer, ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    input_file = relationship(
        "File",
        back_populates="input_files",
        foreign_keys=[input_file_object_id],
        uselist=False,
    )

    refusal = Column(String, nullable=True)

    annotations = relationship(
        "Annotation",
        back_populates="message_part",
    )

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "MessagePart":
        """Create a new message part."""
        message_part = cls(**_sanitize_str_fields(data))
        session.add(message_part)
        await session.flush()
        return message_part

    @classmethod
    async def add_text_delta(
        cls, session: AsyncSession, id_: int, text_delta: str
    ) -> None:
        """Append a text delta to a message part."""
        text_delta = _strip_nulls(text_delta)
        stmt = (
            update(MessagePart)
            .where(MessagePart.id == id_)
            .values(text=MessagePart.text + text_delta)
        )
        await session.execute(stmt)


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True)
    message_id = Column(String, nullable=True)
    message_status = Column(SQLEnum(schemas.MessageStatus), nullable=False)

    run_id = Column(Integer, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False)
    run = relationship("Run", back_populates="messages", uselist=False)

    thread_id = Column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    thread = relationship("Thread", back_populates="messages", uselist=False)

    assistant_id = Column(
        Integer, ForeignKey("assistants.id", ondelete="SET NULL"), nullable=True
    )

    output_index = Column(Integer, nullable=False)
    is_hidden = Column(Boolean, server_default=false())

    role = Column(SQLEnum(schemas.MessageRole), nullable=False)
    phase = Column(String, nullable=True)
    message_metadata = Column("metadata", JSON, nullable=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    file_search_attachments = relationship(
        "File",
        secondary=file_search_attachment_association,
        back_populates="message_attachments_file_search",
    )

    code_interpreter_attachments = relationship(
        "File",
        secondary=code_interpreter_attachment_association,
        back_populates="message_attachments_code_interpreter",
    )

    content = relationship(
        "MessagePart",
        back_populates="message",
    )

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed = Column(DateTime(timezone=True), nullable=True)

    @classmethod
    async def get_messages_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> AsyncGenerator["Message", None]:
        stmt = (
            select(Message)
            .join(Run)
            .filter(Run.thread_id == thread_id)
            .order_by(Message.created.desc())
        )

        result = await session.execute(stmt)
        for row in result:
            yield row.Message

    @classmethod
    async def get_by_id_with_annotations(
        cls, session: AsyncSession, id_: int
    ) -> "Message | None":
        stmt = (
            select(Message)
            .where(Message.id == id_)
            .options(
                selectinload(Message.content).selectinload(MessagePart.annotations),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_openai_message_id(
        cls, session: AsyncSession, message_id: str
    ) -> Optional["Message"]:
        stmt = select(Message).where(Message.message_id == message_id)
        return await session.scalar(stmt)

    @classmethod
    async def contains_file_search_attachment(
        cls, session: AsyncSession, message_id: int, file_id: int
    ) -> bool:
        stmt = (
            select(func.count())
            .select_from(file_search_attachment_association)
            .where(
                file_search_attachment_association.c.message_id == message_id,
                file_search_attachment_association.c.file_id == file_id,
            )
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def contains_code_interpreter_attachment(
        cls, session: AsyncSession, message_id: int, file_id: int
    ) -> bool:
        stmt = (
            select(func.count())
            .select_from(code_interpreter_attachment_association)
            .where(
                code_interpreter_attachment_association.c.message_id == message_id,
                code_interpreter_attachment_association.c.file_id == file_id,
            )
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def detach_file_search_attachment(
        cls, session: AsyncSession, message_id: int, file_id: int
    ) -> None:
        stmt = delete(file_search_attachment_association).where(
            file_search_attachment_association.c.message_id == message_id,
            file_search_attachment_association.c.file_id == file_id,
        )
        await session.execute(stmt)

    @classmethod
    async def detach_code_interpreter_attachment(
        cls, session: AsyncSession, message_id: int, file_id: int
    ) -> None:
        stmt = delete(code_interpreter_attachment_association).where(
            code_interpreter_attachment_association.c.message_id == message_id,
            code_interpreter_attachment_association.c.file_id == file_id,
        )
        await session.execute(stmt)

    @classmethod
    async def thread_has_other_file_search_attachment(
        cls,
        session: AsyncSession,
        thread_id: int,
        file_id: int,
        excluding_message_id: int,
    ) -> bool:
        stmt = (
            select(func.count())
            .select_from(file_search_attachment_association)
            .join(
                Message, Message.id == file_search_attachment_association.c.message_id
            )
            .where(
                Message.thread_id == thread_id,
                file_search_attachment_association.c.file_id == file_id,
                file_search_attachment_association.c.message_id != excluding_message_id,
            )
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def thread_has_other_code_interpreter_attachment(
        cls,
        session: AsyncSession,
        thread_id: int,
        file_id: int,
        excluding_message_id: int,
    ) -> bool:
        stmt = (
            select(func.count())
            .select_from(code_interpreter_attachment_association)
            .join(
                Message,
                Message.id == code_interpreter_attachment_association.c.message_id,
            )
            .where(
                Message.thread_id == thread_id,
                code_interpreter_attachment_association.c.file_id == file_id,
                code_interpreter_attachment_association.c.message_id
                != excluding_message_id,
            )
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def mark_as_incomplete(cls, session: AsyncSession, id: int) -> None:
        """Mark a message as incomplete."""
        stmt = (
            update(Message)
            .where(Message.id == id)
            .values(
                message_status=schemas.MessageStatus.INCOMPLETE,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "Message":
        """Create a new message."""
        message = cls(**data)
        session.add(message)
        await session.flush()
        return message

    @classmethod
    async def mark_status(
        cls,
        session: AsyncSession,
        id: int,
        status: schemas.MessageStatus,
        completed: datetime | None = None,
        phase: str | schemas.MessagePhase | None = None,
    ) -> None:
        """Mark a message as a specific status."""
        values: dict[str, object] = {
            "message_status": status,
            "completed": completed,
        }
        if phase is not None:
            values["phase"] = (
                phase.value if isinstance(phase, schemas.MessagePhase) else phase
            )

        stmt = update(Message).where(Message.id == id).values(**values)
        await session.execute(stmt)


mcp_server_tool_run_association = Table(
    "mcp_server_tool_run_associations",
    Base.metadata,
    Column("mcp_server_tool_id", Integer, ForeignKey("mcp_server_tools.id")),
    Column("run_id", Integer, ForeignKey("runs.id")),
    Index(
        "mcp_server_tool_run_idx",
        "mcp_server_tool_id",
        "run_id",
        unique=True,
    ),
)


class Run(Base):
    __tablename__ = "runs"

    id = Column(Integer, primary_key=True)
    run_id = Column(String, unique=True, nullable=True)

    status = Column(SQLEnum(schemas.RunStatus), nullable=False)
    input_moderation_enabled = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    moderation_checks = relationship(
        "RunModerationCheck", back_populates="run", cascade="all, delete-orphan"
    )
    messages = relationship(
        "Message",
        back_populates="run",
    )

    error_code = Column(String, nullable=True)
    error_message = Column(String, nullable=True)
    incomplete_reason = Column(String, nullable=True)
    moderation = Column(JSON, nullable=True)
    usage = Column(JSON, nullable=True)
    tts_characters = Column(Integer, nullable=True)
    provider_metadata = Column(JSON, nullable=True)

    tool_calls = relationship(
        "ToolCall",
        back_populates="run",
    )

    reasoning_steps = relationship(
        "ReasoningStep",
        back_populates="run",
    )

    thread_id = Column(
        Integer, ForeignKey("threads.id", ondelete="CASCADE"), index=True
    )
    thread = relationship("Thread", back_populates="runs", uselist=False)

    assistant_id = Column(
        Integer, ForeignKey("assistants.id", ondelete="SET NULL"), nullable=True
    )
    model = Column(String, nullable=True)
    reasoning_effort = Column(Integer, nullable=True)
    verbosity = Column(Integer, nullable=True)
    temperature = Column(Float, nullable=True)
    instructions = Column(String, nullable=True)
    tools_available = Column(String, nullable=True)
    mcp_server_tools_available = relationship(
        "MCPServerTool",
        secondary=mcp_server_tool_run_association,
    )

    creator_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed = Column(DateTime(timezone=True), nullable=True)

    @classmethod
    def for_thread(cls, thread: "Thread", **kwargs: Any) -> "Run":
        """Snapshot the input-moderation setting when a generation run is created."""
        return cls(
            thread_id=thread.id,
            input_moderation_enabled=bool(thread.input_moderation_enabled),
            **kwargs,
        )

    @classmethod
    async def get_file_search_files_from_messages(
        cls, session: AsyncSession, run_id: int
    ) -> list[str]:
        """Get all file search file ids from messages in a run."""
        stmt = (
            select(File.file_id)
            .select_from(Run)
            .join(Message, Message.run_id == Run.id)
            .join(
                file_search_attachment_association,
                file_search_attachment_association.c.message_id == Message.id,
            )
            .join(File, File.id == file_search_attachment_association.c.file_id)
            .where(Run.id == run_id)
        )
        result = await session.execute(stmt)
        return [row[0] for row in result.fetchall()]

    @classmethod
    async def get_runs_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> AsyncGenerator["Run", None]:
        """Get all runs associated with a specific thread."""
        stmt = (
            select(Run).where(Run.thread_id == thread_id).order_by(Run.created.desc())
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.Run

    @classmethod
    async def get_runs_by_ids(
        cls, session: AsyncSession, run_ids: Collection[int]
    ) -> dict[int, "Run"]:
        """Fetch runs by their primary keys."""
        if not run_ids:
            return {}

        stmt = select(Run).where(Run.id.in_(run_ids))
        result = await session.execute(stmt)
        return {run.id: run for run in result.scalars()}

    @classmethod
    async def get_by_openai_run_id(
        cls, session: AsyncSession, openai_run_id: str
    ) -> Optional["Run"]:
        stmt = select(Run).where(Run.run_id == openai_run_id)
        return await session.scalar(stmt)

    @classmethod
    async def count_runs_before_run(
        cls,
        session: AsyncSession,
        thread_id: int,
        created: datetime,
        run_pk: int,
    ) -> int:
        """Count runs older than the provided run within a thread."""

        stmt = select(func.count(Run.id)).where(
            Run.thread_id == thread_id,
            or_(
                Run.created < created,
                and_(Run.created == created, Run.id < run_pk),
            ),
        )
        result = await session.execute(stmt)
        count = result.scalar()
        return count or 0

    @classmethod
    async def get_run_window(
        cls,
        session: AsyncSession,
        thread_id: int,
        limit: int,
        before_run_pk: int | None = None,
        order: Literal["asc", "desc"] = "desc",
    ) -> tuple[list[int], bool]:
        """Return run primary keys for a thread respecting pagination semantics."""

        if limit <= 0:
            return [], False

        stmt = select(Run.id, Run.created).where(Run.thread_id == thread_id)

        pivot_run: Optional["Run"] = None
        if before_run_pk is not None:
            pivot_run = await cls.get_by_id(session, before_run_pk)
            if pivot_run is None or pivot_run.thread_id != thread_id:
                return [], False

            stmt = stmt.where(
                or_(
                    Run.created < pivot_run.created,
                    and_(
                        Run.created == pivot_run.created,
                        Run.id < pivot_run.id,
                    ),
                )
            )

        query_order_desc = order == "desc" or before_run_pk is not None

        ordering = (
            (
                desc(Run.created),
                desc(Run.id),
            )
            if query_order_desc
            else (
                asc(Run.created),
                asc(Run.id),
            )
        )

        stmt = stmt.order_by(*ordering).limit(limit + 1)

        result = await session.execute(stmt)
        rows = result.all()

        has_more = len(rows) > limit
        run_rows = rows[:limit]
        run_ids = [row[0] for row in run_rows]

        if query_order_desc and order == "asc":
            run_ids = run_ids[::-1]

        return run_ids, has_more

    @classmethod
    async def get_by_id(cls, session: AsyncSession, id: int) -> "Run":
        """Get a run by its ID."""
        stmt = select(Run).where(Run.id == id)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    @classmethod
    async def mark_as_status(
        cls,
        session: AsyncSession,
        id: int,
        status: schemas.RunStatus,
        error_code: str | int | None,
        error_message: str | None,
        incomplete_reason: str | None,
        moderation: dict[str, Any] | None | _UnsetType = _UNSET,
        completed: bool = True,
        usage: dict[str, Any] | None | _UnsetType = _UNSET,
    ) -> None:
        values: dict[str, Any] = {
            "status": status,
            "error_code": str(error_code) if error_code is not None else None,
            "error_message": error_message,
            "incomplete_reason": incomplete_reason,
            "completed": func.now() if completed else None,
        }
        if moderation is not _UNSET:
            values["moderation"] = moderation
        if usage is not _UNSET:
            values["usage"] = usage

        stmt = update(Run).where(Run.id == id).values(**values)
        await session.execute(stmt)

    @classmethod
    async def update_run_id_status(
        cls,
        session: AsyncSession,
        id_: int,
        run_id: str,
        status: schemas.RunStatus,
    ) -> None:
        """Update the run ID and status for a specific run."""
        stmt = (
            update(Run)
            .where(Run.id == id_)
            .values(
                run_id=run_id,
                status=status,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def update_status(
        cls, session: AsyncSession, id: int, status: schemas.RunStatus
    ) -> None:
        """Update the status for a specific run."""
        stmt = (
            update(Run)
            .where(Run.id == id)
            .values(
                status=status,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def mark_as_pending(
        cls,
        session: AsyncSession,
        id: int,
    ) -> None:
        """Mark a run as pending."""
        stmt = (
            update(Run)
            .where(Run.id == id)
            .values(
                status=schemas.RunStatus.PENDING,
            )
        )
        await session.execute(stmt)

    @classmethod
    async def add_mcp_server_tools(
        cls,
        session: AsyncSession,
        id: int,
        mcp_server_tool_ids: list[int],
    ) -> None:
        """Add MCP server tools to a run."""
        if not mcp_server_tool_ids:
            return
        stmt = (
            _get_upsert_stmt(session)(mcp_server_tool_run_association)
            .values([(tool_id, id) for tool_id in mcp_server_tool_ids])
            .on_conflict_do_nothing(
                index_elements=["mcp_server_tool_id", "run_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def add_mcp_server_tools_return_tools(
        cls,
        session: AsyncSession,
        id: int,
        mcp_server_tool_ids: list[int],
    ) -> list["MCPServerTool"]:
        """Add MCP server tools to a run and return the tools."""
        tools_stmt = select(MCPServerTool).where(
            MCPServerTool.id.in_(mcp_server_tool_ids)
        )
        result = await session.execute(tools_stmt)
        tools = [row[0] for row in result]

        await cls.add_mcp_server_tools(session, id, mcp_server_tool_ids)
        return tools


mcp_server_tool_thread_association = Table(
    "mcp_server_tool_thread_associations",
    Base.metadata,
    Column("mcp_server_tool_id", Integer, ForeignKey("mcp_server_tools.id")),
    Column("thread_id", Integer, ForeignKey("threads.id")),
    Index(
        "mcp_server_tool_thread_idx",
        "mcp_server_tool_id",
        "thread_id",
        unique=True,
    ),
)


class RunModerationCheck(Base):
    """A standalone input-moderation attempt, independent of provider metadata."""

    __tablename__ = "run_moderation_checks"

    id = Column(Integer, primary_key=True)
    run_id = Column(
        Integer, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run = relationship("Run", back_populates="moderation_checks", uselist=False)
    status = Column(
        SQLEnum(schemas.ModerationCheckStatus),
        nullable=False,
        default=schemas.ModerationCheckStatus.PENDING,
        server_default=schemas.ModerationCheckStatus.PENDING.name,
    )
    model = Column(String, nullable=True)
    message_ids = Column(JSON, nullable=False, default=list, server_default="[]")
    result = Column(JSON, nullable=True)
    error = Column(JSON, nullable=True)
    created = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class Thread(Base):
    __tablename__ = "threads"
    __table_args__ = (
        Index(
            "threads_external_principal_assistant_idx",
            "external_principal_id",
            "assistant_id",
            unique=True,
        ),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=True)
    version = Column(Integer, default=1)
    input_moderation_enabled = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    thread_id = Column(String, unique=True)
    class_id = Column(Integer, ForeignKey("classes.id"))
    class_ = relationship("Class", back_populates="threads")
    assistant_id = Column(Integer, ForeignKey("assistants.id"), index=True)
    assistant = relationship("Assistant", back_populates="threads", uselist=False)
    interaction_mode = Column(
        SQLEnum(schemas.InteractionMode),
        server_default=schemas.InteractionMode.CHAT.name,
    )
    display_user_info = Column(Boolean, server_default="false")
    recording_issue = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    upload_issue = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    recording_issue_details = Column(JSON, nullable=True)
    upload_issue_details = Column(JSON, nullable=True)
    prevent_user_thread_deletion = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    voice_mode_recording = relationship(
        "VoiceModeRecording",
        back_populates="thread",
        uselist=False,
    )
    lecture_video_state: Mapped["LectureVideoThreadState | None"] = relationship(
        "LectureVideoThreadState",
        back_populates="thread",
        uselist=False,
        cascade="all, delete-orphan",
    )
    lecture_video_interactions: Mapped[list["LectureVideoInteraction"]] = relationship(
        "LectureVideoInteraction",
        back_populates="thread",
        cascade="all, delete-orphan",
        order_by="LectureVideoInteraction.event_index",
    )
    lecture_slide_state: Mapped["LectureSlideThreadState | None"] = relationship(
        "LectureSlideThreadState",
        back_populates="thread",
        uselist=False,
        cascade="all, delete-orphan",
    )
    lecture_slide_interactions: Mapped[list["LectureSlideInteraction"]] = relationship(
        "LectureSlideInteraction",
        back_populates="thread",
        cascade="all, delete-orphan",
        order_by="LectureSlideInteraction.event_index",
    )
    lecture_video_id = Column(
        Integer,
        ForeignKey(
            "lecture_videos.id",
            name="fk_threads_lecture_video_id_lecture_video",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    lecture_video = relationship(
        "LectureVideo", back_populates="threads", uselist=False
    )
    lecture_slide_deck_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_decks.id",
            name="fk_threads_lecture_slide_deck_id_lecture_slide_deck",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    lecture_slide_deck = relationship(
        "LectureSlideDeck", back_populates="threads", uselist=False
    )
    lecture_slide_translation_id = Column(
        Integer,
        ForeignKey(
            "lecture_slide_translations.id",
            name="fk_threads_lecture_slide_translation_id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    lecture_slide_translation = relationship(
        "LectureSlideTranslation", back_populates="threads", uselist=False
    )
    lecture_language_code = Column(String(16), nullable=True)
    lecture_language_name = Column(String(128), nullable=True)
    instructions = Column(String, nullable=True)
    timezone = Column(String, nullable=True)
    private = Column(Boolean)
    user_message_ct = Column(Integer, server_default="1")
    users = relationship(
        "User",
        secondary=user_thread_association,
        back_populates="threads",
    )
    image_files = relationship(
        "File",
        secondary=image_file_thread_association,
        back_populates="threads_images",
    )
    code_interpreter_files = relationship(
        "File",
        secondary=code_interpreter_file_thread_association,
        back_populates="threads",
    )
    code_interpreter_calls = relationship(
        "CodeInterpreterCall",
        back_populates="thread",
    )
    runs = relationship(
        "Run",
        back_populates="thread",
    )
    messages = relationship(
        "Message",
        back_populates="thread",
    )
    tool_calls = relationship(
        "ToolCall",
        back_populates="thread",
    )
    reasoning_steps = relationship(
        "ReasoningStep",
        back_populates="thread",
    )
    tools_available = Column(String)
    mcp_server_tools_available = relationship(
        "MCPServerTool",
        secondary=mcp_server_tool_thread_association,
    )
    vector_store_id = Column(
        Integer,
        ForeignKey("vector_stores.id", name="fk_threads_vector_store_id_vector_store"),
    )
    vector_store = relationship("VectorStore", back_populates="threads", uselist=False)
    anonymous_sessions = relationship(
        "AnonymousSession",
        back_populates="thread",
    )
    external_principal_id = Column(
        Integer, ForeignKey("external_principals.id"), nullable=True
    )
    conversation_id = Column(String, nullable=True)
    last_activity = Column(
        DateTime(timezone=True), index=True, nullable=False, default=func.now()
    )
    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        index=True,
        server_default=func.now(),
        onupdate=func.now(),
    )

    async def delete(self, session: AsyncSession) -> None:
        stmt_ = delete(user_thread_association).where(
            user_thread_association.c.thread_id == self.id
        )
        run_mcp_stmt = delete(mcp_server_tool_run_association).where(
            mcp_server_tool_run_association.c.run_id.in_(
                select(Run.id).where(Run.thread_id == self.id)
            )
        )
        mcp_stmt = delete(mcp_server_tool_thread_association).where(
            mcp_server_tool_thread_association.c.thread_id == self.id
        )
        stmt = delete(Thread).where(Thread.id == self.id)
        await session.execute(stmt_)
        await session.execute(run_mcp_stmt)
        await session.execute(mcp_stmt)
        await session.execute(stmt)

    @classmethod
    async def create(cls, session: AsyncSession, data: dict) -> "Thread":
        code_interpreter_file_ids = data.pop("code_interpreter_file_ids", [])
        image_file_ids = data.pop("image_file_ids", [])
        thread = Thread(**data)
        session.add(thread)
        await session.flush()

        if code_interpreter_file_ids:
            code_interpreter_file_object_ids = await File.get_object_ids_by_file_id(
                session, code_interpreter_file_ids, class_id=thread.class_id
            )
            file_thread_pairs = [
                (obj_id, thread.id) for obj_id in code_interpreter_file_object_ids
            ]
            stmt = (
                _get_upsert_stmt(session)(code_interpreter_file_thread_association)
                .values(file_thread_pairs)
                .on_conflict_do_nothing(
                    index_elements=["file_id", "thread_id"],
                )
            )
            await session.execute(stmt)

        if image_file_ids:
            image_file_object_ids = await File.get_object_ids_by_file_id(
                session, image_file_ids, class_id=thread.class_id
            )
            file_thread_pairs = [
                (obj_id, thread.id) for obj_id in image_file_object_ids
            ]
            stmt = (
                _get_upsert_stmt(session)(image_file_thread_association)
                .values(file_thread_pairs)
                .on_conflict_do_nothing(
                    index_elements=["file_id", "thread_id"],
                )
            )
            await session.execute(stmt)

        result = await session.execute(
            select(Thread)
            .options(
                selectinload(Thread.users).load_only(
                    User.id,
                    User.created,
                    User.anonymous_link_id,
                    User.first_name,
                    User.last_name,
                    User.display_name,
                    User.email,
                )
            )
            .where(Thread.id == thread.id)
        )
        thread = result.scalars().first()

        return thread

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int, *, for_update: bool = False
    ) -> "Thread":
        stmt = select(Thread).where(Thread.id == int(id_))
        if for_update:
            stmt = stmt.with_for_update()
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class(
        cls, session: AsyncSession, class_id: int, id_: int
    ) -> "Thread | None":
        stmt = select(Thread).where(
            Thread.id == int(id_),
            Thread.class_id == int(class_id),
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class_with_interaction_mode(
        cls, session: AsyncSession, class_id: int, id_: int
    ) -> "Thread | None":
        stmt = (
            select(Thread)
            .where(
                Thread.id == int(id_),
                Thread.class_id == int(class_id),
            )
            .options(load_only(Thread.id, Thread.interaction_mode))
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_ci_file_ids(
        cls, session: AsyncSession, id_: int
    ) -> "Thread":
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(
                selectinload(Thread.code_interpreter_files).load_only(File.file_id)
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_users(cls, session: AsyncSession, id_: int) -> "Thread":
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(
                selectinload(Thread.users).load_only(
                    User.id,
                    User.created,
                    User.anonymous_link_id,
                    User.first_name,
                    User.last_name,
                    User.display_name,
                    User.email,
                )
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_users_voice_mode(
        cls, session: AsyncSession, id_: int
    ) -> "Thread":
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(
                selectinload(Thread.users).load_only(
                    User.id,
                    User.created,
                    User.anonymous_link_id,
                    User.first_name,
                    User.last_name,
                    User.display_name,
                    User.email,
                ),
                selectinload(Thread.voice_mode_recording),
                selectinload(Thread.assistant).load_only(Assistant.name),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_lecture_video_context(
        cls, session: AsyncSession, id_: int
    ) -> "Thread | None":
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(*_thread_lecture_video_context_loaders())
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_with_lecture_slide_context(
        cls, session: AsyncSession, id_: int
    ) -> "Thread | None":
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(*_thread_lecture_slide_context_loaders())
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class_with_lecture_video_context(
        cls, session: AsyncSession, class_id: int, id_: int
    ) -> "Thread | None":
        stmt = (
            select(Thread)
            .where(
                Thread.id == int(id_),
                Thread.class_id == int(class_id),
            )
            .options(*_thread_lecture_video_context_loaders())
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class_with_lecture_slide_context(
        cls, session: AsyncSession, class_id: int, id_: int
    ) -> "Thread | None":
        stmt = (
            select(Thread)
            .where(
                Thread.id == int(id_),
                Thread.class_id == int(class_id),
            )
            .options(*_thread_lecture_slide_context_loaders())
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_class_with_lecture_video_narration_context(
        cls, session: AsyncSession, class_id: int, id_: int
    ) -> "Thread | None":
        stmt = (
            select(Thread)
            .where(
                Thread.id == int(id_),
                Thread.class_id == int(class_id),
            )
            .options(
                selectinload(Thread.assistant).load_only(
                    Assistant.id, Assistant.name, Assistant.lecture_video_id
                ),
                selectinload(Thread.lecture_video_state)
                .load_only(
                    LectureVideoThreadState.state,
                    LectureVideoThreadState.current_question_id,
                    LectureVideoThreadState.active_option_id,
                )
                .options(
                    selectinload(LectureVideoThreadState.current_question).load_only(
                        LectureVideoQuestion.id,
                        LectureVideoQuestion.intro_narration_id,
                    ),
                    selectinload(LectureVideoThreadState.active_option).load_only(
                        LectureVideoQuestionOption.id,
                        LectureVideoQuestionOption.post_narration_id,
                    ),
                ),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_extended_details(
        cls, session: AsyncSession, id_: int
    ) -> "Thread":
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(
                selectinload(Thread.users),
                selectinload(Thread.voice_mode_recording),
                selectinload(Thread.vector_store).selectinload(VectorStore.files),
                selectinload(Thread.code_interpreter_files),
                selectinload(Thread.assistant).options(
                    selectinload(Assistant.vector_store).selectinload(
                        VectorStore.files
                    ),
                    selectinload(Assistant.code_interpreter_files),
                ),
                selectinload(Thread.class_).options(
                    defer(Class.api_key),
                    defer(Class.lms_access_token),
                    defer(Class.lms_refresh_token),
                    selectinload(Class.api_key_obj).options(
                        defer(APIKey.api_key),
                    ),
                ),
                selectinload(Thread.image_files),
                selectinload(Thread.runs).options(
                    selectinload(Run.tool_calls).options(
                        selectinload(ToolCall.outputs),
                        selectinload(ToolCall.results),
                        selectinload(ToolCall.web_search_actions).options(
                            selectinload(WebSearchCallAction.sources),
                        ),
                    ),
                    selectinload(Run.messages).options(
                        selectinload(Message.content).selectinload(
                            MessagePart.annotations
                        ),
                        selectinload(Message.code_interpreter_attachments),
                        selectinload(Message.file_search_attachments),
                    ),
                    selectinload(Run.reasoning_steps).options(
                        selectinload(ReasoningStep.summary_parts),
                        selectinload(ReasoningStep.content_parts),
                    ),
                ),
            )
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_threads_by_assistant_id(
        cls, session: AsyncSession, assistant_id: int, after: datetime | None = None
    ) -> AsyncGenerator["Thread", None]:
        stmt = select(Thread).where(Thread.assistant_id == assistant_id)
        if after:
            stmt = stmt.where(Thread.last_activity > after)
        result = await session.execute(stmt)
        for row in result:
            yield row.Thread

    @classmethod
    async def get_id_by_thread_id(cls, session: AsyncSession, thread_id: str) -> int:
        stmt = select(Thread.id).where(Thread.thread_id == thread_id)
        return await session.scalar(stmt)

    @classmethod
    async def get_ids_by_class_id(
        cls, session: AsyncSession, class_id: int
    ) -> AsyncGenerator["Thread", None]:
        stmt = select(Thread).where(Thread.class_id == int(class_id))
        result = await session.execute(stmt)
        for row in result:
            yield row.Thread

    @classmethod
    async def get_n(
        cls,
        session: AsyncSession,
        n: int = 10,
        before: datetime | None = None,
        filter_batch: Callable[[list["Thread"]], Coroutine[Any, Any, list["Thread"]]]
        | None = None,
        **kwargs,
    ) -> List["Thread"]:
        if n < 1:
            return []
        threads: List["Thread"] = []
        next_latest_time: datetime | None = before
        while len(threads) < n:
            new_threads = list["Thread"]()
            async for new_thread in cls.get_all(
                session, limit=n, before=next_latest_time, **kwargs
            ):
                if not next_latest_time or new_thread.last_activity < next_latest_time:
                    next_latest_time = new_thread.last_activity
                new_threads.append(new_thread)

            if not new_threads:
                break

            if filter_batch:
                new_threads = await filter_batch(new_threads)

            for new_thread in new_threads:
                threads.append(new_thread)

                if len(threads) >= n:
                    break
        return threads

    @classmethod
    async def get_n_by_id(
        cls,
        session: AsyncSession,
        ids: list[int],
        n: int = 10,
        before: datetime | None = None,
        **kwargs,
    ) -> List["Thread"]:
        """Similar to `get_all_by_id` but tries to guarantee `n` results.

        This is useful if we suspect that some of the `ids` in the input do not exist;
        we will keep querying until we have `n` results or we run out of threads to query.
        """
        if n < 1:
            return []
        # We might need to issue multiple queries in case the information in the authz
        # server is out of date (e.g., threads have been deleted but the authz server
        # still thinks they exist).
        threads: List["Thread"] = []
        next_latest_time: datetime | None = before
        while len(threads) < n:
            added_in_page = 0
            async for new_thread in cls.get_all_by_id(
                session, ids, limit=n, before=next_latest_time, **kwargs
            ):
                if not next_latest_time or new_thread.last_activity < next_latest_time:
                    next_latest_time = new_thread.last_activity

                threads.append(new_thread)
                added_in_page += 1

                if len(threads) >= n:
                    break
            if not added_in_page:
                break
        return threads

    @classmethod
    async def get_all_by_id(
        cls,
        session: AsyncSession,
        ids: list[int],
        **kwargs,
    ) -> AsyncGenerator["Thread", None]:
        """Convenience wrapper around `Thread.get_all`.

        See `Thread.get_all` for more information.
        """
        if not ids:
            return

        async for thread in cls.get_all(session, ids=ids, **kwargs):
            yield thread

    @classmethod
    async def get_all(
        cls,
        session: AsyncSession,
        ids: list[int] | None = None,
        limit: int = 10,
        before: datetime | None = None,
        class_id: int | None = None,
        private: bool | None = None,
    ) -> AsyncGenerator["Thread", None]:
        """Get a number of threads optionally filtered by some criteria.

        Might not return exactly the number of threads requested.
        """
        if ids is not None and not ids:
            return

        conditions: list[BinaryExpression[bool]] = []
        if ids:
            conditions.append(Thread.id.in_([int(id_) for id_ in ids]))
        if before:
            conditions.append(Thread.last_activity < before)
        if class_id:
            conditions.append(Thread.class_id == int(class_id))
        if private is not None:
            conditions.append(Thread.private == private)

        condition = and_(True, *conditions)

        stmt = (
            select(Thread)
            .outerjoin(Thread.assistant)
            .options(contains_eager(Thread.assistant).load_only(Assistant.name))
            .options(
                selectinload(Thread.users).load_only(
                    User.id,
                    User.display_name,
                    User.first_name,
                    User.last_name,
                    User.anonymous_link_id,
                    User.created,
                )
            )
            .options(
                selectinload(Thread.anonymous_sessions).load_only(AnonymousSession.id)
            )
            .order_by(Thread.last_activity.desc())
            .where(condition)
            .limit(limit)
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.Thread

    @classmethod
    async def get_by_class_id(
        cls,
        session: AsyncSession,
        class_id: int,
        limit: int = 10,
        before: datetime | None = None,
    ) -> AsyncGenerator["Thread", None]:
        condition = Thread.class_id == int(class_id)
        if before:
            condition = and_(condition, Thread.last_activity < before)
        stmt = (
            select(Thread)
            .order_by(Thread.last_activity.desc())
            .where(condition)
            .limit(limit)
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.Thread

    @classmethod
    async def get_thread_by_class_id(
        cls,
        session: AsyncSession,
        class_id: int,
        desc: bool = True,
        include_only_user_ids: list[int] | None = None,
        include_only_assistant_ids: list[int] | None = None,
        last_activity_after: datetime | None = None,
        last_activity_before: datetime | None = None,
    ) -> AsyncGenerator["Thread", None]:
        condition = Thread.class_id == int(class_id)
        if include_only_user_ids is not None:
            if not include_only_user_ids:
                return
            condition = and_(
                condition, Thread.users.any(User.id.in_(include_only_user_ids))
            )
        if include_only_assistant_ids is not None:
            if not include_only_assistant_ids:
                return
            condition = and_(
                condition, Thread.assistant_id.in_(include_only_assistant_ids)
            )
        if last_activity_after:
            condition = and_(condition, Thread.last_activity >= last_activity_after)
        if last_activity_before:
            condition = and_(condition, Thread.last_activity <= last_activity_before)
        stmt = (
            select(Thread)
            .options(
                selectinload(Thread.users).options(
                    load_only(
                        User.id,
                        User.created,
                        User.anonymous_link_id,
                        User.display_name,
                        User.first_name,
                        User.last_name,
                        User.email,
                    ),
                    selectinload(User.anonymous_link).load_only(
                        AnonymousLink.name, AnonymousLink.share_token
                    ),
                ),
            )
            .order_by(Thread.updated.desc() if desc else Thread.updated.asc())
            .where(condition)
        )
        result = await session.execute(stmt)
        for row in result:
            yield row.Thread

    @classmethod
    async def add_code_interpreter_files(
        cls,
        session: AsyncSession,
        thread_id: int,
        file_ids: list[str],
        *,
        class_id: int,
    ) -> None:
        """Attach files using the resource's class already validated by the caller."""
        if not file_ids:
            return
        file_object_ids = await File.get_object_ids_by_file_id(
            session,
            file_ids,
            class_id=int(class_id),
        )
        file_thread_pairs = [(obj_id, thread_id) for obj_id in file_object_ids]
        stmt = (
            _get_upsert_stmt(session)(code_interpreter_file_thread_association)
            .values(file_thread_pairs)
            .on_conflict_do_nothing(
                index_elements=["file_id", "thread_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def get_file_ids_by_id(
        cls, session: AsyncSession, id_: int
    ) -> AsyncGenerator[str, None]:
        stmt = (
            select(Thread)
            .where(Thread.id == int(id_))
            .options(
                selectinload(Thread.code_interpreter_files).load_only(File.file_id)
            )
        )
        thread = await session.scalar(stmt)
        if not thread:
            return
        for file in thread.code_interpreter_files:
            yield file.file_id

    @classmethod
    async def update_tools_available(
        cls,
        session: AsyncSession,
        assistant_id: int,
        tools: str,
        version: int,
        interaction_mode: str,
    ) -> None:
        stmt = (
            update(Thread)
            .where(
                and_(
                    Thread.assistant_id == assistant_id,
                    Thread.version == version,
                    Thread.interaction_mode == interaction_mode,
                )
            )
            .values(tools_available=tools)
        )
        await session.execute(stmt)

    @classmethod
    async def update_mcp_server_tools_available(
        cls,
        session: AsyncSession,
        assistant_id: int,
        mcp_tool_ids: list[int],
        version: int,
        interaction_mode: str,
    ) -> None:
        """Update MCP server tools available for all threads of an assistant."""
        # Get all thread IDs that match the criteria
        thread_ids_stmt = select(Thread.id).where(
            and_(
                Thread.assistant_id == assistant_id,
                Thread.version == version,
                Thread.interaction_mode == interaction_mode,
            )
        )
        result = await session.execute(thread_ids_stmt)
        thread_ids = [row[0] for row in result.fetchall()]

        if not thread_ids:
            return

        # Delete existing associations for these threads
        delete_stmt = delete(mcp_server_tool_thread_association).where(
            mcp_server_tool_thread_association.c.thread_id.in_(thread_ids)
        )
        await session.execute(delete_stmt)

        # Insert new associations
        if mcp_tool_ids:
            values = [
                (tool_id, thread_id)
                for thread_id in thread_ids
                for tool_id in mcp_tool_ids
            ]
            insert_stmt = (
                _get_upsert_stmt(session)(mcp_server_tool_thread_association)
                .values(values)
                .on_conflict_do_nothing(
                    index_elements=["mcp_server_tool_id", "thread_id"],
                )
            )
            await session.execute(insert_stmt)

    @classmethod
    async def synchronize_thread_mcp_server_tools(
        cls,
        session: AsyncSession,
        thread_id: int,
        mcp_tool_ids: list[int],
    ) -> None:
        """Synchronize MCP server tools for a thread."""
        # Delete existing associations for this thread
        delete_stmt = delete(mcp_server_tool_thread_association).where(
            mcp_server_tool_thread_association.c.thread_id == thread_id
        )
        await session.execute(delete_stmt)

        # Insert new associations
        if mcp_tool_ids:
            values = [(tool_id, thread_id) for tool_id in mcp_tool_ids]
            insert_stmt = (
                _get_upsert_stmt(session)(mcp_server_tool_thread_association)
                .values(values)
                .on_conflict_do_nothing(
                    index_elements=["mcp_server_tool_id", "thread_id"],
                )
            )
            await session.execute(insert_stmt)

    @classmethod
    async def add_mcp_server_tools(
        cls,
        session: AsyncSession,
        thread_id: int,
        mcp_tool_ids: list[int],
    ) -> None:
        """Add MCP server tools to a thread."""
        if not mcp_tool_ids:
            return
        stmt = (
            _get_upsert_stmt(session)(mcp_server_tool_thread_association)
            .values([(tool_id, thread_id) for tool_id in mcp_tool_ids])
            .on_conflict_do_nothing(
                index_elements=["mcp_server_tool_id", "thread_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def get_mcp_tool_ids_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> list[int]:
        stmt = select(mcp_server_tool_thread_association.c.mcp_server_tool_id).where(
            mcp_server_tool_thread_association.c.thread_id == thread_id
        )
        result = await session.execute(stmt)
        return [row[0] for row in result.fetchall()]

    @classmethod
    async def add_image_files(
        cls,
        session: AsyncSession,
        thread_id: int,
        file_ids: list[str],
        *,
        class_id: int,
    ) -> None:
        """Attach files using the resource's class already validated by the caller."""
        if not file_ids:
            return
        image_file_object_ids = await File.get_object_ids_by_file_id(
            session,
            file_ids,
            class_id=int(class_id),
        )
        image_file_thread_pairs = [
            (obj_id, thread_id) for obj_id in image_file_object_ids
        ]

        stmt = (
            _get_upsert_stmt(session)(image_file_thread_association)
            .values(image_file_thread_pairs)
            .on_conflict_do_nothing(
                index_elements=["file_id", "thread_id"],
            )
        )
        await session.execute(stmt)

    @classmethod
    async def get_image_file_by_thread_id_and_file_id(
        cls, session: AsyncSession, thread_id: int, file_id: str
    ) -> File | None:
        stmt = (
            select(File)
            .join(image_file_thread_association)
            .where(
                and_(
                    image_file_thread_association.c.thread_id == thread_id,
                    File.file_id == file_id,
                )
            )
            .options(selectinload(File.s3_file))
        )
        return await session.scalar(stmt)

    @classmethod
    async def thread_vector_store_contains_file(
        cls, session: AsyncSession, thread_id: int, file_id: int
    ) -> bool:
        stmt = (
            select(func.count())
            .select_from(Thread)
            .join(
                file_vector_store_association,
                file_vector_store_association.c.vector_store_id
                == Thread.vector_store_id,
            )
            .where(
                Thread.id == thread_id,
                file_vector_store_association.c.file_id == file_id,
            )
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def thread_code_interpreter_contains_file(
        cls, session: AsyncSession, thread_id: int, file_id: int
    ) -> bool:
        stmt = (
            select(func.count())
            .select_from(code_interpreter_file_thread_association)
            .where(
                code_interpreter_file_thread_association.c.thread_id == thread_id,
                code_interpreter_file_thread_association.c.file_id == file_id,
            )
        )
        return bool(await session.scalar(stmt))

    @classmethod
    async def detach_file_from_thread_vector_store(
        cls, session: AsyncSession, thread_id: int, file_id: int
    ) -> None:
        vector_store_id = (
            select(Thread.vector_store_id)
            .where(Thread.id == thread_id)
            .scalar_subquery()
        )
        stmt = delete(file_vector_store_association).where(
            file_vector_store_association.c.vector_store_id == vector_store_id,
            file_vector_store_association.c.file_id == file_id,
        )
        await session.execute(stmt)

    @classmethod
    async def detach_file_from_thread_code_interpreter(
        cls, session: AsyncSession, thread_id: int, file_id: int
    ) -> None:
        stmt = delete(code_interpreter_file_thread_association).where(
            code_interpreter_file_thread_association.c.thread_id == thread_id,
            code_interpreter_file_thread_association.c.file_id == file_id,
        )
        await session.execute(stmt)

    @classmethod
    async def get_file_search_files(
        cls, session: AsyncSession, thread_id: int
    ) -> dict[str, str]:
        stmt = (
            select(Thread)
            .outerjoin(Thread.assistant)
            .options(
                contains_eager(Thread.assistant).load_only(Assistant.vector_store_id)
            )
            .where(Thread.id == thread_id)
        )
        thread = await session.scalar(stmt)
        if not thread:
            return {}
        return await cls.get_file_search_files_by_thread(session, thread)

    @classmethod
    async def get_thread_components(
        cls, session: AsyncSession, thread_id: int
    ) -> tuple[Union["Assistant", None], dict[str, str], dict[str, "File"]]:
        stmt = (
            select(Thread)
            .options(joinedload(Thread.assistant))
            .where(Thread.id == thread_id)
        )
        thread = await session.scalar(stmt)

        if not thread:
            return None, {}, {}

        file_search_result, attachment_files = await asyncio.gather(
            cls.get_file_search_files_by_thread(session, thread),
            cls.get_thread_attachment_files(session, thread.id),
        )
        return thread.assistant, file_search_result or {}, attachment_files or {}

    @classmethod
    async def get_file_search_files_assistant(
        cls, session: AsyncSession, thread_id: int
    ) -> tuple[Union["Assistant", None], dict[str, str]]:
        stmt = (
            select(Thread)
            .options(joinedload(Thread.assistant))
            .where(Thread.id == thread_id)
        )
        thread = await session.scalar(stmt)

        if not thread:
            return None, {}

        return thread.assistant, await cls.get_file_search_files_by_thread(
            session, thread
        )

    @classmethod
    async def get_thread_attachment_files(
        cls, session: AsyncSession, id_: int
    ) -> dict[str, "File"]:
        stmt = (
            select(Thread)
            .options(joinedload(Thread.code_interpreter_files))
            .where(Thread.id == int(id_))
        )
        thread = await session.scalar(stmt)
        if not thread:
            return {}
        files_dict = await cls.get_code_interpreter_files_by_thread_id(
            session, thread.id
        )
        files_dict.update(
            await cls.get_vector_store_attachments_by_thread(session, thread)
        )
        return files_dict

    @classmethod
    async def get_vector_store_attachments_by_thread(
        cls, session: AsyncSession, thread: "Thread"
    ) -> dict[str, "File"]:
        if not thread.vector_store_id:
            return {}
        results = await VectorStore.get_files_by_id(session, thread.vector_store_id)
        return {file.file_id: file for file in results}

    @classmethod
    async def get_code_interpreter_files_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> dict[str, "File"]:
        stmt = (
            select(File)
            .join(code_interpreter_file_thread_association)
            .where(code_interpreter_file_thread_association.c.thread_id == thread_id)
        )
        result = await session.execute(stmt)
        files = result.scalars().all()
        return {file.file_id: file for file in files}

    @classmethod
    async def get_code_interpreter_file_obj_ids_including_assistant(
        cls, session: AsyncSession, thread_id: int, assistant_id: int
    ) -> list[str]:
        stmt = (
            select(File.file_id)
            .select_from(File)
            .join(
                code_interpreter_file_assistant_association,
                code_interpreter_file_assistant_association.c.file_id == File.id,
                isouter=True,
            )
            .join(
                code_interpreter_file_thread_association,
                code_interpreter_file_thread_association.c.file_id == File.id,
                isouter=True,
            )
            .where(
                or_(
                    code_interpreter_file_thread_association.c.thread_id == thread_id,
                    code_interpreter_file_assistant_association.c.assistant_id
                    == assistant_id,
                )
            )
            .distinct()
        )
        result = await session.execute(stmt)
        return result.scalars().all()

    @classmethod
    async def get_max_output_sequence(
        cls, session: AsyncSession, thread_id: int
    ) -> int:
        combined = union_all(
            select(Message.output_index.label("output_index")).where(
                Message.thread_id == thread_id
            ),
            select(ToolCall.output_index.label("output_index")).where(
                ToolCall.thread_id == thread_id
            ),
        ).subquery()

        stmt = select(func.coalesce(func.max(combined.c.output_index), -1))

        result = await session.execute(stmt)
        return result.scalar_one()

    @classmethod
    async def get_file_search_files_by_thread(
        cls, session: AsyncSession, thread: "Thread"
    ) -> dict[str, str]:
        vector_store_ids: list[int] = []
        if thread.assistant and thread.assistant.vector_store_id:
            vector_store_ids.append(thread.assistant.vector_store_id)
        if thread.vector_store_id:
            vector_store_ids.append(thread.vector_store_id)
        if not vector_store_ids:
            return {}
        tasks = [
            VectorStore.get_file_names_ids_by_id(session, vector_store_id)
            for vector_store_id in vector_store_ids
        ]
        results = await asyncio.gather(*tasks)
        return {k: v for result in results for k, v in result.items()}

    @classmethod
    async def get_by_id_with_assistant(
        cls,
        session: AsyncSession,
        thread_id: int,
        *,
        for_update: bool = False,
        include_voice_mode_recording: bool = False,
    ) -> "Thread":
        """Get a thread by its thread_id with the assistant eager loaded."""
        options = [joinedload(Thread.assistant)]
        if include_voice_mode_recording:
            options.append(selectinload(Thread.voice_mode_recording))
        stmt = select(Thread).options(*options).where(Thread.id == thread_id)
        if for_update:
            stmt = stmt.with_for_update(of=Thread)
        result = await session.execute(stmt)
        thread = result.scalar()
        return thread

    @classmethod
    async def list_messages(
        cls,
        session: AsyncSession,
        thread_id: int,
        limit: int = 100,
        before: int | None = None,
        after: int | None = None,
        order: Literal["asc", "desc"] = "desc",
        include_annotations: bool = False,
    ) -> list["Message"]:
        stmt = select(Message).where(Message.thread_id == thread_id)

        if before is not None:
            stmt = stmt.where(Message.id < before)
        if after is not None:
            stmt = stmt.where(Message.id > after)

        ordering = (
            asc(Message.output_index) if order == "asc" else desc(Message.output_index)
        )
        stmt = stmt.order_by(ordering).limit(limit)
        if include_annotations:
            stmt = stmt.options(
                selectinload(Message.content).selectinload(MessagePart.annotations)
            )
        else:
            stmt = stmt.options(selectinload(Message.content))

        result = await session.execute(stmt)
        return result.scalars().all()

    @classmethod
    async def list_all_messages_gen(
        cls,
        session: AsyncSession,
        thread_id: int,
        roles: Collection[schemas.MessageRole] | None = None,
    ) -> AsyncGenerator["Message", None]:
        filters = [Message.thread_id == thread_id]
        if roles is not None:
            filters.append(Message.role.in_(roles))
        async for message in cls._list_messages_with_filters_gen(session, filters):
            yield message

    @classmethod
    async def list_user_assistant_messages_with_run_developer_gen(
        cls,
        session: AsyncSession,
        thread_id: int,
        run_id: int,
        *,
        include_developer_messages: bool = False,
    ) -> AsyncGenerator["Message", None]:
        developer_filters = [Message.run_id == run_id]
        if include_developer_messages:
            developer_filters = []
        filters = [
            Message.thread_id == thread_id,
            or_(
                Message.role.in_(
                    [schemas.MessageRole.USER, schemas.MessageRole.ASSISTANT]
                ),
                and_(
                    Message.role == schemas.MessageRole.DEVELOPER,
                    *developer_filters,
                ),
            ),
        ]
        async for message in cls._list_messages_with_filters_gen(session, filters):
            yield message

    @classmethod
    async def _list_messages_with_filters_gen(
        cls,
        session: AsyncSession,
        filters: Sequence[Any],
    ) -> AsyncGenerator["Message", None]:
        stmt = (
            select(Message)
            .where(*filters)
            .options(
                selectinload(Message.content).selectinload(MessagePart.annotations),
                selectinload(Message.content).selectinload(MessagePart.input_file),
                selectinload(Message.file_search_attachments),
                selectinload(Message.code_interpreter_attachments),
            )
        )
        result = await session.execute(stmt)
        for message in result.scalars().all():
            yield message

    @classmethod
    async def list_all_tool_calls_gen(
        cls,
        session: AsyncSession,
        thread_id: int,
    ) -> AsyncGenerator["ToolCall", None]:
        stmt = (
            select(ToolCall)
            .where(ToolCall.thread_id == thread_id)
            .options(
                selectinload(ToolCall.results),
                selectinload(ToolCall.outputs),
                selectinload(ToolCall.web_search_actions).selectinload(
                    WebSearchCallAction.sources
                ),
                selectinload(ToolCall.mcp_server_tool),
                selectinload(ToolCall.mcp_tools_listed),
            )
        )
        result = await session.execute(stmt)
        for tool_call in result.scalars().all():
            yield tool_call

    @classmethod
    async def list_all_reasoning_steps_gen(
        cls,
        session: AsyncSession,
        thread_id: int,
    ) -> AsyncGenerator["ReasoningStep", None]:
        stmt = (
            select(ReasoningStep)
            .where(ReasoningStep.thread_id == thread_id)
            .options(
                selectinload(ReasoningStep.content_parts),
                selectinload(ReasoningStep.summary_parts),
            )
        )
        result = await session.execute(stmt)
        for reasoning_step in result.scalars().all():
            yield reasoning_step

    @classmethod
    async def list_messages_tool_calls(
        cls,
        session: AsyncSession,
        thread_id: int,
        run_ids: Collection[int],
        order: Literal["asc", "desc"] = "desc",
        include_hidden_messages: bool = False,
    ) -> tuple[list["Message"], list["ToolCall"], list["ReasoningStep"]]:
        if not run_ids:
            return [], [], []

        ordering = (
            asc(Message.output_index) if order == "asc" else desc(Message.output_index)
        )
        tool_ordering = (
            asc(ToolCall.output_index)
            if order == "asc"
            else desc(ToolCall.output_index)
        )
        reasoning_ordering = (
            asc(ReasoningStep.output_index)
            if order == "asc"
            else desc(ReasoningStep.output_index)
        )

        message_filters = [
            Message.thread_id == thread_id,
            Message.run_id.in_(run_ids),
        ]
        if not include_hidden_messages:
            message_filters.append(Message.is_hidden.is_(False))
            message_filters.append(
                Message.role.not_in(
                    [schemas.MessageRole.DEVELOPER, schemas.MessageRole.SYSTEM]
                )
            )

        messages = await session.execute(
            select(Message)
            .where(*message_filters)
            .order_by(ordering)
            .options(
                selectinload(Message.content).selectinload(MessagePart.annotations),
                selectinload(Message.file_search_attachments),
                selectinload(Message.code_interpreter_attachments),
            )
        )
        tool_calls = await session.execute(
            select(ToolCall)
            .where(
                ToolCall.thread_id == thread_id,
                ToolCall.run_id.in_(run_ids),
            )
            .order_by(tool_ordering)
            .options(
                selectinload(ToolCall.results),
                selectinload(ToolCall.outputs),
                selectinload(ToolCall.web_search_actions).selectinload(
                    WebSearchCallAction.sources
                ),
                selectinload(ToolCall.mcp_server_tool),
                selectinload(ToolCall.mcp_tools_listed),
            )
        )
        reasoning_steps = await session.execute(
            select(ReasoningStep)
            .where(
                ReasoningStep.thread_id == thread_id,
                ReasoningStep.run_id.in_(run_ids),
            )
            .order_by(reasoning_ordering)
            .options(
                selectinload(ReasoningStep.summary_parts),
            )
        )

        return (
            messages.scalars().all(),
            tool_calls.scalars().all(),
            reasoning_steps.scalars().all(),
        )

    @classmethod
    async def get_all_threads_by_version(
        cls, session: AsyncSession, version: int
    ) -> AsyncGenerator["Thread", None]:
        """Get all threads by version."""
        stmt = select(Thread).where(Thread.version == version)
        result = await session.execute(stmt)
        for thread in result:
            yield thread.Thread

    @classmethod
    async def get_latest_run_by_thread_id(
        cls, session: AsyncSession, thread_id: int
    ) -> "Run":
        """Get the latest run for a specific thread."""
        stmt = (
            select(Run)
            .where(Run.thread_id == thread_id)
            .order_by(Run.created.desc())
            .limit(1)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    @classmethod
    async def has_flagged_moderation(
        cls, session: AsyncSession, thread_id: int
    ) -> bool:
        """A flagged input closes the conversation, even if moderation is disabled later."""
        return bool(
            await session.scalar(
                select(
                    select(RunModerationCheck.id)
                    .join(Run, Run.id == RunModerationCheck.run_id)
                    .where(
                        Run.thread_id == thread_id,
                        RunModerationCheck.status
                        == schemas.ModerationCheckStatus.FLAGGED,
                    )
                    .exists()
                )
            )
        )


lti_registration_institution_association = Table(
    "lti_registrations_institutions",
    Base.metadata,
    Column("lti_registration_id", Integer, ForeignKey("lti_registrations.id")),
    Column("institution_id", Integer, ForeignKey("institutions.id")),
    Index(
        "lti_registration_institution_idx",
        "lti_registration_id",
        "institution_id",
        unique=True,
    ),
)


class LTIRegistration(Base):
    __tablename__ = "lti_registrations"

    __table_args__ = (
        Index("lti_canvas_account_lti_guid_idx", "canvas_account_lti_guid"),
    )

    id = Column(Integer, primary_key=True)
    issuer = Column(String, nullable=False)
    client_id = Column(String)
    auth_login_url = Column(String, nullable=False)
    auth_token_url = Column(String, nullable=False)
    key_set_url = Column(String, nullable=False)
    token_algorithm = Column(SQLEnum(schemas.LTITokenAlgorithm), nullable=False)
    lms_platform = Column(SQLEnum(schemas.LMSPlatform), nullable=True)
    canvas_account_name = Column(String, nullable=True)
    canvas_account_lti_guid = Column(String, nullable=True)

    openid_configuration = Column(String, nullable=True)
    registration_data = Column(String, nullable=True)
    institutions = relationship(
        "Institution",
        secondary=lti_registration_institution_association,
    )

    admin_name = Column(String, nullable=True)
    admin_email = Column(String, nullable=True)
    friendly_name = Column(String, nullable=True)

    enabled = Column(Boolean, default=False)
    review_status = Column(
        SQLEnum(schemas.LTIRegistrationReviewStatus),
        server_default=schemas.LTIRegistrationReviewStatus.PENDING.name,
    )
    internal_notes = Column(String, nullable=True)
    review_notes = Column(String, nullable=True)
    review_by_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    review_by = relationship("User", uselist=False)
    lti_classes = relationship("LTIClass", back_populates="registration")

    created = Column(DateTime(timezone=True), server_default=func.now())
    updated = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @property
    def registration_method(self) -> schemas.LTIRegistrationMethod:
        try:
            registration_data = json.loads(self.registration_data or "{}")
        except (json.JSONDecodeError, TypeError):
            return schemas.LTIRegistrationMethod.DYNAMIC
        if isinstance(registration_data, dict) and all(
            key in registration_data
            for key in ("oidc_initiation_url", "target_link_uri", "extensions")
        ):
            return schemas.LTIRegistrationMethod.MANUAL
        return schemas.LTIRegistrationMethod.DYNAMIC

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        data: dict,
        institution_ids: list[int] | None = None,
    ) -> "LTIRegistration":
        registration = LTIRegistration(**data)
        session.add(registration)
        await session.flush()

        if institution_ids:
            institution_registration_pairs = [
                {"lti_registration_id": registration.id, "institution_id": inst_id}
                for inst_id in institution_ids
            ]
            stmt = (
                _get_upsert_stmt(session)(lti_registration_institution_association)
                .values(institution_registration_pairs)
                .on_conflict_do_nothing(
                    index_elements=["lti_registration_id", "institution_id"],
                )
            )
            await session.execute(stmt)

        return registration

    @classmethod
    async def get_by_issuer_and_client_id(
        cls,
        session: AsyncSession,
        issuer: str,
        client_id: str,
    ) -> "LTIRegistration | None":
        stmt = select(LTIRegistration).where(
            LTIRegistration.issuer == issuer,
            LTIRegistration.client_id == client_id,
        )
        return await session.scalar(stmt)

    @classmethod
    async def get_canvas_quickstart_candidates(
        cls,
        session: AsyncSession,
        issuer: str,
        canvas_account_lti_guid: str,
    ) -> list["LTIRegistration"]:
        stmt = (
            select(LTIRegistration)
            .where(
                LTIRegistration.issuer == issuer,
                LTIRegistration.lms_platform == schemas.LMSPlatform.CANVAS,
                LTIRegistration.canvas_account_lti_guid == canvas_account_lti_guid,
                LTIRegistration.client_id.is_not(None),
                or_(
                    LTIRegistration.review_status
                    == schemas.LTIRegistrationReviewStatus.PENDING,
                    and_(
                        LTIRegistration.review_status
                        == schemas.LTIRegistrationReviewStatus.APPROVED,
                        LTIRegistration.enabled.is_(True),
                    ),
                ),
            )
            .options(selectinload(LTIRegistration.institutions))
            .order_by(LTIRegistration.updated.desc(), LTIRegistration.id.desc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @classmethod
    async def get_all(cls, session: AsyncSession) -> list["LTIRegistration"]:
        stmt = (
            select(LTIRegistration)
            .options(selectinload(LTIRegistration.institutions))
            .options(selectinload(LTIRegistration.review_by))
            .order_by(LTIRegistration.created.desc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LTIRegistration | None":
        stmt = (
            select(LTIRegistration)
            .where(LTIRegistration.id == id_)
            .options(selectinload(LTIRegistration.institutions))
            .options(selectinload(LTIRegistration.review_by))
            .options(selectinload(LTIRegistration.lti_classes))
        )
        return await session.scalar(stmt)

    @classmethod
    async def update(
        cls,
        session: AsyncSession,
        id_: int,
        data: dict,
        reviewer_id: int | None = None,
        institution_ids: list[int] | None = None,
    ) -> "LTIRegistration | None":
        registration = await cls.get_by_id(session, id_)
        if not registration:
            return None
        for key, value in data.items():
            if hasattr(registration, key):
                setattr(registration, key, value)
        if reviewer_id is not None:
            registration.review_by_id = reviewer_id
        if institution_ids is not None:
            registration.institutions = await Institution.get_all_by_id(
                session, institution_ids
            )
        session.add(registration)
        await session.flush()
        await session.refresh(registration)
        return registration

    @classmethod
    async def set_enabled(
        cls, session: AsyncSession, id_: int, enabled: bool
    ) -> "LTIRegistration | None":
        registration = await cls.get_by_id(session, id_)
        if not registration:
            return None
        registration.enabled = enabled
        session.add(registration)
        await session.flush()
        await session.refresh(registration)
        return registration

    @classmethod
    async def set_institutions(
        cls, session: AsyncSession, id_: int, institution_ids: list[int]
    ) -> "LTIRegistration | None":
        registration = await cls.get_by_id(session, id_)
        if not registration:
            return None
        if institution_ids:
            institutions = await Institution.get_all_by_id(session, institution_ids)
            registration.institutions = institutions
        else:
            registration.institutions = []
        session.add(registration)
        await session.flush()
        await session.refresh(registration)
        return registration


class LTIOIDCSession(Base):
    __tablename__ = "lti_oidc_sessions"

    id = Column(Integer, primary_key=True)

    # OIDC request/response correlation + CSRF mitigation
    state = Column(String, nullable=False, unique=True)

    # Store a hash of the nonce (rather than the raw nonce) to reduce sensitive data at rest.
    nonce_sha256 = Column(String, nullable=False)

    issuer = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    deployment_id = Column(String, nullable=True)

    redirect_uri = Column(String, nullable=True)
    target_link_uri = Column(String, nullable=True)
    login_hint = Column(String, nullable=True)
    lti_message_hint = Column(String, nullable=True)
    extra = Column(String, nullable=True)

    created = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_lti_oidc_expires_at", "expires_at"),
        Index("idx_lti_oidc_consumed_at", "consumed_at"),
    )

    @staticmethod
    def generate_state(num_bytes: int = 32) -> str:
        return secrets.token_urlsafe(num_bytes)

    @staticmethod
    def generate_nonce(num_bytes: int = 32) -> str:
        return secrets.token_urlsafe(num_bytes)

    @staticmethod
    def hash_nonce(nonce: str) -> str:
        return hashlib.sha256(nonce.encode("utf-8")).hexdigest()

    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    def is_expired(self, now: datetime) -> bool:
        return self.expires_at <= now

    @classmethod
    async def create_pending(
        cls,
        session: AsyncSession,
        *,
        issuer: str,
        client_id: str,
        now: datetime,
        ttl_seconds: int = 600,
        deployment_id: str | None = None,
        redirect_uri: str | None = None,
        target_link_uri: str | None = None,
        login_hint: str | None = None,
        lti_message_hint: str | None = None,
        extra: dict[str, Any] | None = None,
        state: str | None = None,
        nonce: str | None = None,
    ) -> tuple["LTIOIDCSession", str, str]:
        """
        Create a pending OIDC session for LTI login.

        Returns (session_row, state, nonce). Only the nonce hash is persisted.
        """
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")

        state_value = state or cls.generate_state()
        nonce_value = nonce or cls.generate_nonce()

        session_row = LTIOIDCSession(
            state=state_value,
            nonce_sha256=cls.hash_nonce(nonce_value),
            issuer=issuer,
            client_id=client_id,
            deployment_id=deployment_id,
            redirect_uri=redirect_uri,
            target_link_uri=target_link_uri,
            login_hint=login_hint,
            lti_message_hint=lti_message_hint,
            extra=json.dumps(extra) if extra is not None else None,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )

        session.add(session_row)
        await session.flush()
        return session_row, state_value, nonce_value

    @classmethod
    async def get_by_state(
        cls, session: AsyncSession, state: str
    ) -> "LTIOIDCSession | None":
        stmt = select(LTIOIDCSession).where(LTIOIDCSession.state == state)
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id(
        cls, session: AsyncSession, id_: int
    ) -> "LTIOIDCSession | None":
        stmt = select(LTIOIDCSession).where(LTIOIDCSession.id == int(id_))
        return await session.scalar(stmt)

    @classmethod
    async def get_by_id_for_update(
        cls, session: AsyncSession, id_: int
    ) -> "LTIOIDCSession | None":
        """Load and lock a session until the current transaction completes."""
        stmt = (
            select(LTIOIDCSession)
            .where(LTIOIDCSession.id == int(id_))
            .with_for_update()
        )
        return await session.scalar(stmt)

    @classmethod
    async def validate_and_consume(
        cls,
        session: AsyncSession,
        *,
        state: str,
        nonce: str,
        now: datetime,
        issuer: str | None = None,
        client_id: str | None = None,
        deployment_id: str | None = None,
    ) -> "LTIOIDCSession | None":
        """
        Validate a launch callback against a pending session and mark it consumed.

        Returns the session row if valid; otherwise returns None.
        """
        oidc_session = await cls.get_by_state(session, state)
        if oidc_session is None:
            return None

        if oidc_session.is_consumed() or oidc_session.is_expired(now):
            return None

        if issuer is not None and oidc_session.issuer != issuer:
            return None
        if client_id is not None and oidc_session.client_id != client_id:
            return None
        if deployment_id is not None and oidc_session.deployment_id != deployment_id:
            return None

        if oidc_session.nonce_sha256 != cls.hash_nonce(nonce):
            return None

        oidc_session.consumed_at = now
        session.add(oidc_session)
        await session.flush()
        return oidc_session
