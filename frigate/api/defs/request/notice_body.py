from pydantic import BaseModel, Field


class NoticeIdBody(BaseModel):
    id: str = Field(title="Notice or check row id")
