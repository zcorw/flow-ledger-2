import uuid

from pydantic import BaseModel, ConfigDict, Field


class ReceiptExtraction(BaseModel):
    """Nullable strings preserve decimal precision and uncertainty from the image."""

    model_config = ConfigDict(extra="forbid", strict=True)

    is_receipt: bool
    amount: str | None = Field(max_length=32)
    expense_date: str | None = Field(max_length=32)
    currency_code: str | None = Field(max_length=16)
    merchant: str | None = Field(max_length=150)
    warnings: list[str] = Field(max_length=6)


class ReceiptCandidate(BaseModel):
    amount: str
    expenseDate: str
    currencyCode: str
    merchant: str
    warnings: list[str]
    category: str = ""
    accountId: str = ""
    accountName: str = ""


class ReceiptBatchDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    receipt_ids: list[uuid.UUID] = Field(alias="receiptIds", min_length=1, max_length=100)


class ReceiptBatchDeleteResponse(BaseModel):
    deletedCount: int
    deletedIds: list[str]


class ReceiptJobError(BaseModel):
    code: str
    message: str


class ReceiptRecognitionJobResponse(BaseModel):
    receiptId: str
    status: str
    stage: str
    stageLabel: str
    progress: int = Field(ge=0, le=100)
    pollIntervalMs: int = Field(default=1000, ge=0)
    elapsedMs: int = Field(default=0, ge=0)
    candidate: ReceiptCandidate | None = None
    error: ReceiptJobError | None = None
