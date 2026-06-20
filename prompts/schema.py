from enum import Enum
from typing import Optional

from pydantic import BaseModel


class Category(str, Enum):
    A = "A"
    B = "B"
    C = "C"


class Prompt(BaseModel):
    prompt_id: str
    category: Category
    text: str
    expected_count: int = 1
    search: bool = False
    metadata: Optional[dict] = None
