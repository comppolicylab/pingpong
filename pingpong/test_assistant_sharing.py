from datetime import timedelta

from pingpong import models
from pingpong.now import utcnow
import pingpong.schemas as schemas

from .testutil import with_authz, with_institution, with_user


@with_user(123)
@with_institution(1, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "can_edit", "assistant:1"),
        ("user:123", "can_share_assistants", "class:1"),
        ("anonymous_user:session-token-123", "anonymous_party", "thread:1"),
        ("anonymous_user:session-token-123", "can_upload_user_files", "class:1"),
    ]
)
async def test_unshare_assistant_revokes_share_without_lazy_loading(
    api, authz, db, institution, valid_user_token
):
    async with db.async_session() as session:
        creator = models.User(email="creator@test.org")
        session.add(creator)
        await session.flush()

        class_ = models.Class(
            id=1,
            name="Test Class",
            institution_id=institution.id,
        )
        session.add(class_)
        await session.flush()

        assistant = models.Assistant(
            id=1,
            name="Test Assistant",
            instructions="Test instructions",
            description="Test description",
            interaction_mode=schemas.InteractionMode.CHAT,
            model="gpt-4o-mini",
            temperature=0.2,
            class_id=class_.id,
            tools="[]",
            creator_id=creator.id,
            published=None,
            version=3,
        )
        session.add(assistant)
        await session.flush()

        share_link = await models.AnonymousLink.create(
            session,
            share_token="share-token-123",
            assistant_id=assistant.id,
        )
        link_user = await models.User.create_anonymous_user(session, share_link.id)
        session.add(models.Thread(id=1, version=3, tools_available="[]"))
        await session.flush()
        await models.AnonymousSession.create(
            session, "session-token-123", thread_id=1, user_id=link_user.id
        )
        await session.commit()

    response = api.delete(
        f"/api/v1/class/{class_.id}/assistant/{assistant.id}/share/{share_link.id}",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

    async with db.async_session() as session:
        updated_share_link = await models.AnonymousLink.get_by_id(
            session, share_link.id
        )
        assert updated_share_link.active is False
        assert updated_share_link.revoked_at is not None

    async with db.async_session() as session:
        assert await models.User.get_by_share_token(session, "share-token-123") is None
        assert await models.User.get_by_session_token(session, "session-token-123") == (
            None,
            None,
        )

    calls = await authz.get_all_calls()
    assert (
        "revoke",
        "anonymous_user:session-token-123",
        "anonymous_party",
        "thread:1",
    ) in calls
    assert (
        "revoke",
        "anonymous_user:session-token-123",
        "can_upload_user_files",
        "class:1",
    ) in calls


async def test_anonymous_session_expires(db):
    async with db.async_session() as session:
        share_link = models.AnonymousLink(share_token="share-token-456", active=True)
        session.add(share_link)
        await session.flush()
        link_user = await models.User.create_anonymous_user(session, share_link.id)
        await models.AnonymousSession.create(
            session, "fresh-token", user_id=link_user.id
        )
        stale = await models.AnonymousSession.create(
            session, "stale-token", user_id=link_user.id
        )
        stale.created = utcnow() - models.ANONYMOUS_SESSION_TTL - timedelta(minutes=1)
        await session.commit()

        assert (await models.User.get_by_session_token(session, "fresh-token"))[0]
        assert await models.User.get_by_session_token(session, "stale-token") == (
            None,
            None,
        )
