import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, undefer

from pingpong import models, schemas
from pingpong.lecture_slide_processing import realign_stored_slide_context

logger = logging.getLogger(__name__)


async def backfill_slide_context(
    session: AsyncSession, *, deck_id: int | None = None, apply: bool = False
) -> int:
    deck = models.LectureSlideDeck
    query = (
        select(deck)
        .where(
            deck.context_version == 5,
            deck.status == schemas.LectureSlideDeckStatus.READY,
        )
        .options(undefer(deck.context_data), selectinload(deck.pages))
        .order_by(deck.id)
        .limit(25)
    )
    if deck_id is not None:
        query = query.where(deck.id == deck_id)
    if apply:
        query = query.with_for_update()

    changed = 0
    last_id = 0
    while batch := (await session.scalars(query.where(deck.id > last_id))).all():
        last_id = batch[-1].id
        for item in batch:
            if realign_stored_slide_context(item):
                logger.info("Realigning slide context for deck %s", item.id)
                changed += 1
        if apply:
            await session.commit()
        else:
            await session.rollback()
    return changed
