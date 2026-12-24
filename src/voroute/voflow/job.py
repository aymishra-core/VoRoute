"""Confirmation job and the status machine that decides when a call may be retried."""

from datetime import datetime
from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, Field

from voroute.models import Order
from voroute.voflow.script import build_script


class JobStatus(str, Enum):
    PENDING = "PENDING"
    CALLING = "CALLING"
    CONFIRMED = "CONFIRMED"
    DECLINED = "DECLINED"
    UNCLEAR = "UNCLEAR"
    FAILED = "FAILED"
    MAX_RETRIES = "MAX_RETRIES"
    CANCELLED = "CANCELLED"


class CapturePath(str, Enum):
    SPEECH = "speech"
    KEYPAD = "keypad"
    UNCLEAR = "unclear"


_OUTCOMES = {JobStatus.CONFIRMED, JobStatus.DECLINED, JobStatus.UNCLEAR}
_ALREADY_FINAL = {
    JobStatus.CONFIRMED,
    JobStatus.DECLINED,
    JobStatus.UNCLEAR,
    JobStatus.FAILED,
    JobStatus.MAX_RETRIES,
}

_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.PENDING: {JobStatus.CALLING, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.CALLING: {
        JobStatus.CONFIRMED,
        JobStatus.DECLINED,
        JobStatus.UNCLEAR,
        JobStatus.FAILED,
        JobStatus.MAX_RETRIES,
        JobStatus.PENDING,
        JobStatus.CANCELLED,
    },
    JobStatus.FAILED: {JobStatus.PENDING},
    JobStatus.CONFIRMED: set(),
    JobStatus.DECLINED: set(),
    JobStatus.UNCLEAR: set(),
    JobStatus.MAX_RETRIES: set(),
    JobStatus.CANCELLED: set(),
}


class InvalidJobTransition(Exception):
    """Raised when a job is moved along an edge the status machine does not allow."""


class ConfirmationJob(BaseModel):
    """Everything a confirmation call needs, except how to place it."""

    job_id: str = Field(default_factory=lambda: str(uuid4()))
    order_id: str
    customer_name: str
    phone: str
    amount: float
    script: str
    attempt_count: int = 0
    max_attempts: int = 3
    status: JobStatus = JobStatus.PENDING
    speech_result: str = ""
    capture_path: str = ""
    transcript: str = ""
    keypad_offered: bool = False
    call_sid: str = ""
    next_attempt_at: datetime | None = None
    ordered_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_order(cls, order: Order, brand_name: str = "") -> "ConfirmationJob":
        return cls(
            order_id=order.order_id,
            customer_name=order.customer_name,
            phone=order.phone,
            amount=order.amount,
            script=build_script(order, brand_name),
        )

    def transition(self, status: JobStatus) -> None:
        allowed = _TRANSITIONS[self.status]
        if status not in allowed:
            raise InvalidJobTransition(
                f"cannot move {self.status.value} → {status.value}"
            )
        self.status = status

    def record_outcome(self, status: JobStatus, path: CapturePath) -> None:
        """Store a customer answer. UNCLEAR is terminal and is not a retry."""

        if status not in _OUTCOMES:
            raise InvalidJobTransition(f"cannot record {status.value} as a call outcome")
        self.transition(status)
        self.capture_path = path.value

    def mark_unplaced(self) -> None:
        """The first dial never left us. This is not a customer answer and not a retry."""

        if self.status is not JobStatus.PENDING:
            raise InvalidJobTransition(
                f"cannot record an unplaced call from {self.status.value}"
            )
        self.next_attempt_at = None
        self.transition(JobStatus.FAILED)

    def record_failure(self) -> None:
        """Count a failed attempt. Under the cap the job can be retried; at the cap it stops."""

        if self.status is not JobStatus.CALLING:
            raise InvalidJobTransition(
                f"cannot record a failure from {self.status.value}"
            )
        next_attempt = self.attempt_count + 1
        outcome = (
            JobStatus.MAX_RETRIES
            if next_attempt >= self.max_attempts
            else JobStatus.FAILED
        )
        self.transition(outcome)
        self.attempt_count = next_attempt

    def defer_retry(self, when: datetime) -> None:
        """Count this miss and wait until `when` for the next dial on this same job."""

        if self.status is not JobStatus.CALLING:
            raise InvalidJobTransition(
                f"cannot defer a retry from {self.status.value}"
            )
        self.attempt_count += 1
        self.transition(JobStatus.PENDING)
        self.next_attempt_at = when
        self.speech_result = ""
        self.transcript = ""
        self.capture_path = ""
        self.keypad_offered = False
        self.call_sid = ""

    def cancel_dispatched(self) -> str:
        """The order already shipped. Stop dialing. This is not a customer answer."""

        if self.status is JobStatus.CANCELLED:
            return "cancelled"
        if self.status in _ALREADY_FINAL:
            return "already_final"
        self.next_attempt_at = None
        self.transition(JobStatus.CANCELLED)
        return "cancelled"

    def queue_retry(self) -> None:
        """Requeue a failed job. Refuses once attempt_count has reached max_attempts."""

        if self.attempt_count >= self.max_attempts:
            raise InvalidJobTransition(
                f"attempt_count={self.attempt_count} has reached "
                f"max_attempts={self.max_attempts}"
            )
        self.transition(JobStatus.PENDING)
