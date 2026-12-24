"""The only SQL surface. Webhooks load a job by id; orders belong to the pilot merchant."""

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from voroute.config import settings
from voroute.models import Order
from voroute.tables import JobRow, MerchantRow, OrderRow, OutcomeRow, UserRow
from voroute.voflow.job import ConfirmationJob, JobStatus

_ANSWERED = {
    JobStatus.CONFIRMED.value,
    JobStatus.DECLINED.value,
    JobStatus.UNCLEAR.value,
}
PILOT_NAME = "Pilot"


class DuplicateOrder(Exception):
    """This merchant already has a row for that store order id."""


class DuplicateEmail(Exception):
    """That email is already registered."""


class DuplicateToken(Exception):
    """The generated intake-token hash collided. The caller retries once."""


class TokenReplaceRefused(Exception):
    """This merchant's intake-token hash cannot be replaced."""


class StoredUser(NamedTuple):
    id: str
    merchant_id: str
    email: str
    password_hash: str


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ensure_pilot_merchant() -> str:
    """One merchant for the shared VOROUTE_API_KEY. Created the first time the key is set."""

    key = settings.voroute_api_key.strip()
    if not key:
        raise RuntimeError("VOROUTE_API_KEY is not set")
    digest = token_hash(key)
    with _session() as session:
        found = session.scalar(
            select(MerchantRow).where(MerchantRow.api_token_hash == digest)
        )
        if found is not None:
            return found.id
        merchant = MerchantRow(
            id=str(uuid4()), name=PILOT_NAME, brand_name="", api_token_hash=digest
        )
        session.add(merchant)
        session.commit()
        return merchant.id


def create_account(
    name: str, email: str, password_hash: str, api_token_hash: str
) -> tuple[str, str]:
    """Insert one merchant and its first user. Both rows commit or neither does."""

    merchant_id = str(uuid4())
    user_id = str(uuid4())
    with _session() as session:
        session.add(
            MerchantRow(
                id=merchant_id,
                name=name,
                brand_name=name,
                api_token_hash=api_token_hash,
            )
        )
        try:
            session.flush()
            session.add(
                UserRow(
                    id=user_id,
                    merchant_id=merchant_id,
                    email=email,
                    password_hash=password_hash,
                )
            )
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if "api_token_hash" in str(exc.orig):
                raise DuplicateToken from exc
            raise DuplicateEmail(email) from exc
    return user_id, merchant_id


def find_user_by_email(email: str) -> StoredUser | None:
    with _session() as session:
        row = session.scalar(select(UserRow).where(UserRow.email == email))
        if row is None:
            return None
        return _stored_user(row)


def find_user_by_id(user_id: str) -> StoredUser | None:
    with _session() as session:
        row = session.get(UserRow, user_id)
        if row is None:
            return None
        return _stored_user(row)


def merchant_id_for_token(token: str) -> str | None:
    """Resolve a signup intake token. The pilot row is only reached via VOROUTE_API_KEY."""

    if not token.strip():
        return None
    digest = token_hash(token)
    with _session() as session:
        found = session.scalar(
            select(MerchantRow).where(MerchantRow.api_token_hash == digest)
        )
        if found is None or found.name == PILOT_NAME:
            return None
        return found.id


def replace_api_token_hash(merchant_id: str, api_token_hash: str) -> None:
    """Overwrite one merchant's intake-token hash. The pilot row is left alone."""

    with _session() as session:
        row = session.get(MerchantRow, merchant_id)
        if row is None or row.name == PILOT_NAME:
            raise TokenReplaceRefused
        row.api_token_hash = api_token_hash
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if "api_token_hash" in str(exc.orig) or "UNIQUE" in str(exc).upper():
                raise DuplicateToken from exc
            raise


def merchant_brand_name(merchant_id: str) -> str:
    with _session() as session:
        value = session.scalar(
            select(MerchantRow.brand_name).where(MerchantRow.id == merchant_id)
        )
        return "" if value is None else str(value).strip()


def set_merchant_brand_name(merchant_id: str, brand_name: str) -> None:
    """Update the spoken brand. The shared pilot row is left alone."""

    cleaned = brand_name.strip()
    if len(cleaned) > 200 or cleaned == PILOT_NAME:
        raise ValueError("brand name is invalid")
    with _session() as session:
        row = session.get(MerchantRow, merchant_id)
        if row is None or row.name == PILOT_NAME:
            raise ValueError("brand name is invalid")
        row.brand_name = cleaned
        session.commit()


def merchant_api_token_hash(merchant_id: str) -> str | None:
    with _session() as session:
        return session.scalar(
            select(MerchantRow.api_token_hash).where(MerchantRow.id == merchant_id)
        )


def account_counts() -> tuple[int, int]:
    with _session() as session:
        merchants = session.scalar(select(func.count()).select_from(MerchantRow))
        users = session.scalar(select(func.count()).select_from(UserRow))
        return int(merchants or 0), int(users or 0)


class MerchantCounts(NamedTuple):
    confirmed: int
    declined: int
    unclear: int
    in_progress: int
    failed: int
    cancelled: int


class OrderListItem(NamedTuple):
    created_at: datetime
    external_order_id: str
    customer_name: str
    phone: str
    amount: float
    status: str
    capture_path: str
    order_id: str
    job_id: str | None
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime | None


class OutcomeDay(NamedTuple):
    day: str
    label: str
    confirmed: int
    declined: int
    unclear: int


class Dashboard(NamedTuple):
    counts: MerchantCounts
    decline_share: float | None
    orders: list[OrderListItem]
    confirmed_value: float
    confirm_rate: float | None
    orders_handled: int
    outcomes: list[OutcomeDay]


class OrderDetail(NamedTuple):
    order_id: str
    external_order_id: str
    customer_name: str
    phone: str
    amount: float
    created_at: datetime
    status: str
    capture_path: str
    job_id: str | None
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime | None


class JobDetail(NamedTuple):
    job_id: str
    order_id: str
    external_order_id: str
    customer_name: str
    phone: str
    amount: float
    status: str
    capture_path: str
    created_at: datetime


_RECENT_LIMIT = 50
_OUTCOME_DAYS = 14
_IST = ZoneInfo("Asia/Kolkata")
_IN_PROGRESS = {JobStatus.PENDING.value, JobStatus.CALLING.value}
_FAILED = {JobStatus.FAILED.value, JobStatus.MAX_RETRIES.value}
_OUTCOME_KEYS = {
    JobStatus.CONFIRMED.value: "confirmed",
    JobStatus.DECLINED.value: "declined",
    JobStatus.UNCLEAR.value: "unclear",
}


def dashboard_for(merchant_id: str) -> Dashboard:
    """Counts and the newest orders for one merchant."""

    with _session() as session:
        counts = _merchant_counts(session, merchant_id)
        orders = _recent_orders(session, merchant_id)
        confirmed_value = _confirmed_value(session, merchant_id)
        outcomes = _outcome_days(session, merchant_id)
    completed = counts.confirmed + counts.declined + counts.unclear
    return Dashboard(
        counts=counts,
        decline_share=_decline_share(counts.confirmed, counts.declined),
        orders=orders,
        confirmed_value=confirmed_value,
        confirm_rate=None if completed == 0 else counts.confirmed / completed,
        orders_handled=(
            counts.confirmed
            + counts.declined
            + counts.unclear
            + counts.in_progress
            + counts.failed
            + counts.cancelled
        ),
        outcomes=outcomes,
    )


def order_for_merchant(merchant_id: str, order_id: str) -> OrderDetail | None:
    """One order when the id and the merchant both match."""

    with _session() as session:
        order = session.scalar(
            select(OrderRow).where(
                OrderRow.id == order_id,
                OrderRow.merchant_id == merchant_id,
            )
        )
        if order is None:
            return None
        job = _latest_job(session, merchant_id, order.id)
        return _order_detail(order, job)


def job_for_merchant(merchant_id: str, job_id: str) -> JobDetail | None:
    """One job when the id and the merchant both match."""

    with _session() as session:
        job = session.scalar(
            select(JobRow).where(
                JobRow.id == job_id,
                JobRow.merchant_id == merchant_id,
            )
        )
        if job is None:
            return None
        order = session.scalar(
            select(OrderRow).where(
                OrderRow.id == job.order_id,
                OrderRow.merchant_id == merchant_id,
            )
        )
        if order is None:
            return None
        return _job_detail(job, order)


def _merchant_counts(session: Session, merchant_id: str) -> MerchantCounts:
    rows = session.execute(
        select(JobRow.status, func.count())
        .where(JobRow.merchant_id == merchant_id)
        .group_by(JobRow.status)
    ).all()
    tally = {status: int(count) for status, count in rows}
    return MerchantCounts(
        confirmed=tally.get(JobStatus.CONFIRMED.value, 0),
        declined=tally.get(JobStatus.DECLINED.value, 0),
        unclear=tally.get(JobStatus.UNCLEAR.value, 0),
        in_progress=sum(tally.get(status, 0) for status in _IN_PROGRESS),
        failed=sum(tally.get(status, 0) for status in _FAILED),
        cancelled=tally.get(JobStatus.CANCELLED.value, 0),
    )


def _recent_orders(session: Session, merchant_id: str) -> list[OrderListItem]:
    orders = session.scalars(
        select(OrderRow)
        .where(OrderRow.merchant_id == merchant_id)
        .order_by(OrderRow.created_at.desc())
        .limit(_RECENT_LIMIT)
    ).all()
    if not orders:
        return []
    jobs = session.scalars(
        select(JobRow).where(
            JobRow.merchant_id == merchant_id,
            JobRow.order_id.in_([order.id for order in orders]),
        )
    ).all()
    latest: dict[str, JobRow] = {}
    for job in jobs:
        current = latest.get(job.order_id)
        if current is None or _job_rank(job) >= _job_rank(current):
            latest[job.order_id] = job
    return [_list_item(order, latest.get(order.id)) for order in orders]


def job_id_for_merchant_order(merchant_id: str, external_order_id: str) -> str | None:
    """The latest job for this merchant's store order id. Another merchant's id misses."""

    with _session() as session:
        order = session.scalar(
            select(OrderRow).where(
                OrderRow.merchant_id == merchant_id,
                OrderRow.external_order_id == external_order_id,
            )
        )
        if order is None:
            return None
        job = _latest_job(session, merchant_id, order.id)
        if job is None:
            return None
        return job.id


def _latest_job(session: Session, merchant_id: str, order_id: str) -> JobRow | None:
    jobs = session.scalars(
        select(JobRow).where(
            JobRow.merchant_id == merchant_id,
            JobRow.order_id == order_id,
        )
    ).all()
    if not jobs:
        return None
    return max(jobs, key=_job_rank)


def _confirmed_value(session: Session, merchant_id: str) -> float:
    """Sum of amounts for orders whose latest job is CONFIRMED."""

    orders = session.scalars(
        select(OrderRow).where(OrderRow.merchant_id == merchant_id)
    ).all()
    if not orders:
        return 0.0
    jobs = session.scalars(
        select(JobRow).where(
            JobRow.merchant_id == merchant_id,
            JobRow.order_id.in_([order.id for order in orders]),
        )
    ).all()
    latest: dict[str, JobRow] = {}
    for job in jobs:
        current = latest.get(job.order_id)
        if current is None or _job_rank(job) >= _job_rank(current):
            latest[job.order_id] = job
    total = 0.0
    for order in orders:
        job = latest.get(order.id)
        if job is not None and job.status == JobStatus.CONFIRMED.value:
            total += float(order.amount)
    return total


def _outcome_days(session: Session, merchant_id: str) -> list[OutcomeDay]:
    """Confirmed, declined, and unclear counts for each of the last 14 IST days."""

    today = datetime.now(timezone.utc).astimezone(_IST).date()
    start = today - timedelta(days=_OUTCOME_DAYS - 1)
    buckets = {
        start + timedelta(days=offset): {"confirmed": 0, "declined": 0, "unclear": 0}
        for offset in range(_OUTCOME_DAYS)
    }
    orders = session.scalars(
        select(OrderRow).where(OrderRow.merchant_id == merchant_id)
    ).all()
    if orders:
        jobs = session.scalars(
            select(JobRow).where(
                JobRow.merchant_id == merchant_id,
                JobRow.order_id.in_([order.id for order in orders]),
            )
        ).all()
        latest: dict[str, JobRow] = {}
        for job in jobs:
            current = latest.get(job.order_id)
            if current is None or _job_rank(job) >= _job_rank(current):
                latest[job.order_id] = job
        for order in orders:
            created = order.created_at
            moment = created if created.tzinfo is not None else created.replace(tzinfo=timezone.utc)
            day = moment.astimezone(_IST).date()
            bucket = buckets.get(day)
            if bucket is None:
                continue
            job = latest.get(order.id)
            if job is None:
                continue
            key = _OUTCOME_KEYS.get(job.status)
            if key is not None:
                bucket[key] += 1
    return [
        OutcomeDay(
            day=day.isoformat(),
            label=day.strftime("%-d %b"),
            confirmed=buckets[day]["confirmed"],
            declined=buckets[day]["declined"],
            unclear=buckets[day]["unclear"],
        )
        for day in (start + timedelta(days=offset) for offset in range(_OUTCOME_DAYS))
    ]


def _decline_share(confirmed: int, declined: int) -> float | None:
    decisive = confirmed + declined
    if decisive == 0:
        return None
    return declined / decisive


def _job_rank(job: JobRow) -> tuple[datetime, str]:
    updated = job.updated_at if isinstance(job.updated_at, datetime) else datetime.min
    return updated, job.id


def _list_item(order: OrderRow, job: JobRow | None) -> OrderListItem:
    return OrderListItem(
        created_at=order.created_at,
        external_order_id=order.external_order_id,
        customer_name=order.customer_name,
        phone=order.phone,
        amount=order.amount,
        status="" if job is None else job.status,
        capture_path="" if job is None else job.capture_path,
        order_id=order.id,
        job_id=None if job is None else job.id,
        attempt_count=0 if job is None else job.attempt_count,
        max_attempts=3 if job is None else job.max_attempts,
        next_attempt_at=None if job is None else _as_utc(job.next_attempt_at),
    )


def _order_detail(order: OrderRow, job: JobRow | None) -> OrderDetail:
    return OrderDetail(
        order_id=order.id,
        external_order_id=order.external_order_id,
        customer_name=order.customer_name,
        phone=order.phone,
        amount=order.amount,
        created_at=order.created_at,
        status="" if job is None else job.status,
        capture_path="" if job is None else job.capture_path,
        job_id=None if job is None else job.id,
        attempt_count=0 if job is None else job.attempt_count,
        max_attempts=3 if job is None else job.max_attempts,
        next_attempt_at=None if job is None else _as_utc(job.next_attempt_at),
    )


def _job_detail(job: JobRow, order: OrderRow) -> JobDetail:
    return JobDetail(
        job_id=job.id,
        order_id=order.id,
        external_order_id=order.external_order_id,
        customer_name=order.customer_name,
        phone=order.phone,
        amount=order.amount,
        status=job.status,
        capture_path=job.capture_path,
        created_at=job.created_at,
    )


def create_pending(merchant_id: str, order: Order) -> ConfirmationJob:
    job = ConfirmationJob.from_order(order, merchant_brand_name(merchant_id))
    order_row = OrderRow(
        id=str(uuid4()),
        merchant_id=merchant_id,
        external_order_id=order.order_id,
        customer_name=order.customer_name,
        phone=order.phone,
        amount=order.amount,
        cod=order.cod,
    )
    job_row = JobRow(
        id=job.job_id,
        merchant_id=merchant_id,
        order_id=order_row.id,
        script=job.script,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        status=job.status.value,
        speech_result="",
        capture_path="",
        transcript="",
        keypad_offered=False,
    )
    with _session() as session:
        session.add(order_row)
        try:
            session.flush()
            session.add(job_row)
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if not is_duplicate_order(exc):
                raise
            raise DuplicateOrder(order.order_id) from exc
    return job


def fetch_job(job_id: str) -> ConfirmationJob | None:
    with _session() as session:
        row = session.get(JobRow, job_id)
        if row is None:
            return None
        order = session.get(OrderRow, row.order_id)
        if order is None:
            return None
        return _to_job(row, order)


def is_duplicate_order(exc: BaseException) -> bool:
    """True only for the per-merchant order id constraint, on Postgres or SQLite."""

    message = str(exc).lower()
    if "uq_orders_merchant_external" in message:
        return True
    return "orders.merchant_id" in message and "orders.external_order_id" in message


def mark_place_failed(job_id: str) -> None:
    """Move a still-pending job to FAILED. A later state is left alone."""

    def _fail(job: ConfirmationJob) -> None:
        if job.status is not JobStatus.PENDING:
            return
        job.mark_unplaced()

    locked_update(job_id, _fail)


def due_job_ids(now: datetime) -> list[str]:
    """Pending jobs whose next dial is due. The caller claims each row before dialing."""

    moment = _as_utc(now)
    with _session() as session:
        rows = session.scalars(
            select(JobRow).where(
                JobRow.status == JobStatus.PENDING.value,
                JobRow.next_attempt_at.is_not(None),
            )
        ).all()
    due: list[str] = []
    for row in rows:
        at = _as_utc(row.next_attempt_at)
        if moment is not None and at is not None and at <= moment:
            due.append(row.id)
    return due


def stuck_calling_ids(updated_before: datetime) -> list[str]:
    """CALLING rows with no call id, last touched before `updated_before`."""

    limit = _as_utc(updated_before)
    with _session() as session:
        rows = session.scalars(
            select(JobRow).where(JobRow.status == JobStatus.CALLING.value)
        ).all()
    stuck: list[str] = []
    for row in rows:
        if row.call_sid:
            continue
        updated = _as_utc(row.updated_at)
        if limit is not None and updated is not None and updated <= limit:
            stuck.append(row.id)
    return stuck


def mark_calling(job_id: str, call_sid: str) -> ConfirmationJob:
    def _mark(job: ConfirmationJob) -> None:
        job.transition(JobStatus.CALLING)
        job.call_sid = call_sid
        job.next_attempt_at = None

    updated = locked_update(job_id, _mark)
    if updated is None:
        raise RuntimeError(f"job {job_id} disappeared before the call was marked")
    return updated[1]


def locked_update(
    job_id: str,
    mutate: Callable[[ConfirmationJob], object],
) -> tuple[object, ConfirmationJob] | None:
    """Lock the job row, run the state machine, and insert at most one outcome."""

    from voroute.db import prepare_database, session_factory

    prepare_database()
    session = session_factory()()
    try:
        with session.begin():
            row = session.scalar(
                select(JobRow).where(JobRow.id == job_id).with_for_update()
            )
            if row is None:
                return None
            order = session.get(OrderRow, row.order_id)
            if order is None:
                return None
            job = _to_job(row, order)
            result = mutate(job)
            _write_job(row, job)
            if job.status.value in _ANSWERED and job.capture_path:
                already = session.scalar(
                    select(OutcomeRow).where(OutcomeRow.job_id == job.job_id)
                )
                if already is None:
                    session.add(
                        OutcomeRow(
                            id=str(uuid4()),
                            merchant_id=row.merchant_id,
                            job_id=row.id,
                            order_id=row.order_id,
                            status=job.status.value,
                            capture_path=job.capture_path,
                            transcript=job.transcript,
                        )
                    )
            return result, job
    finally:
        session.close()


def order_merchant_id(external_order_id: str) -> str | None:
    with _session() as session:
        row = session.scalar(
            select(OrderRow).where(OrderRow.external_order_id == external_order_id)
        )
        if row is None:
            return None
        return row.merchant_id


def outcome_count(job_id: str) -> int:
    with _session() as session:
        rows = session.scalars(
            select(OutcomeRow).where(OutcomeRow.job_id == job_id)
        ).all()
        return len(rows)


def _stored_user(row: UserRow) -> StoredUser:
    return StoredUser(
        id=row.id,
        merchant_id=row.merchant_id,
        email=row.email,
        password_hash=row.password_hash,
    )


def _session() -> Session:
    from voroute.db import prepare_database, session_factory

    prepare_database()
    return session_factory()()


def _to_job(row: JobRow, order: OrderRow) -> ConfirmationJob:
    return ConfirmationJob(
        job_id=row.id,
        order_id=order.external_order_id,
        customer_name=order.customer_name,
        phone=order.phone,
        amount=order.amount,
        script=row.script,
        attempt_count=row.attempt_count,
        max_attempts=row.max_attempts,
        status=JobStatus(row.status),
        speech_result=row.speech_result,
        capture_path=row.capture_path,
        transcript=row.transcript,
        keypad_offered=row.keypad_offered,
        call_sid=row.call_sid or "",
        next_attempt_at=_as_utc(row.next_attempt_at),
        ordered_at=_as_utc(order.created_at),
        updated_at=_as_utc(row.updated_at),
    )


def _write_job(row: JobRow, job: ConfirmationJob) -> None:
    row.status = job.status.value
    row.attempt_count = job.attempt_count
    row.max_attempts = job.max_attempts
    row.script = job.script
    row.speech_result = job.speech_result
    row.capture_path = job.capture_path
    row.transcript = job.transcript
    row.keypad_offered = job.keypad_offered
    row.call_sid = job.call_sid or None
    row.next_attempt_at = job.next_attempt_at


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
