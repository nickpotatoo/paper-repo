"""流水线使用的可注入能力。"""

from collections.abc import Iterable
from typing import Protocol

from src.PDFProcessing.models import PdfSource, PdfInfo, ExtractOptions, ExtractionResult, ExtractedDocument
from .models import ExtractionChunk, GeneratedPaperContent, TaskStatusUpdate


class PaperExtractor(Protocol):
    def inspect_pdf(self, source: PdfSource) -> PdfInfo: ...
    def extract_document(self, source: PdfSource, options: ExtractOptions | None = None) -> ExtractionResult: ...
    def export_markdown(self, document: ExtractedDocument, *, include_locations: bool = True) -> str: ...


class ContentGenerator(Protocol):
    def compress_extraction(
        self, text: str, *, max_chunk_chars: int, additional_prompt: str = "",
    ) -> list[ExtractionChunk]:
        """按字符数硬切提取原文并逐块压缩，按原顺序返回已填充 compressed_text 的分块。"""
        ...

    def generate_metadata(self, chunks: Iterable[ExtractionChunk], *, additional_prompt: str = "") -> dict: ...
    def generate_classification(
        self, chunks: Iterable[ExtractionChunk], taxonomy: dict, *, additional_prompt: str = "",
    ) -> dict: ...
    def generate_rough_summary(self, chunks: Iterable[ExtractionChunk], *, additional_prompt: str = "") -> str: ...
    def generate_detailed_summary(self, chunks: Iterable[ExtractionChunk], *, additional_prompt: str = "") -> str: ...

    def generate_all(
        self, chunks: Iterable[ExtractionChunk], taxonomy: dict, *, additional_prompt: str = "",
    ) -> GeneratedPaperContent:
        """按输入顺序逐块更新四项草稿，返回最后一轮的结果。"""
        ...


class PaperVectorGenerator(Protocol):
    def create_vector(self, paper_id: str, /) -> list[dict]: ...


class StatusCallback(Protocol):
    def __call__(self, update: TaskStatusUpdate) -> None: ...
