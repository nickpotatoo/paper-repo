"""基于大模型的论文内容生成。"""

from collections.abc import Iterable
import json
from typing import TypeVar

from src.LLMClient.interfaces import LLMClient
from src.LLMClient.deepseek import DeepSeekClient
from . import prompts
from .models import ExtractionChunk, GeneratedPaperContent


Draft = TypeVar("Draft", dict, str)


class LLMContentGenerator:
    """将论文内容交给注入的 LLM 客户端，返回阶段所需内容。"""

    def __init__(self, client: LLMClient | None = None):
        self.client = client if client is not None else DeepSeekClient()

    @staticmethod
    def _content(result, expected):
        if result.finish_reason != "stop":
            raise ValueError(f"模型输出未正常结束: {result.finish_reason}")
        content = result.content
        if not isinstance(content, expected) or not content:
            raise ValueError("模型输出为空或格式不正确")
        if isinstance(content, str) and not content.strip():
            raise ValueError("模型输出为空")
        return content

    @staticmethod
    def _with_additional_prompt(user_prompt: str, additional_prompt: str) -> str:
        if not additional_prompt.strip():
            return user_prompt
        return prompts.REGENERATION_REQUEST.format(prompt=additional_prompt.strip(), content=user_prompt)

    def compress_extraction(
        self, text: str, *, max_chunk_chars: int, additional_prompt: str = "",
    ) -> list[ExtractionChunk]:
        """按字符数切块，用大模型逐块压缩并返回原文和结果。"""
        chunks = list(ExtractionChunk.from_text(text, max_chunk_chars=max_chunk_chars))
        if len(text) <= max_chunk_chars:
            return chunks
        for chunk in chunks:
            user_prompt = self._with_additional_prompt(chunk.text, additional_prompt)
            result = self.client.completion(prompts.COMPRESS_EXTRACTION_CHUNK, user_prompt)
            chunk.compressed_text = self._content(result, str)
        return chunks

    def _generate_from_chunks(
        self, chunks: Iterable[ExtractionChunk], instructions: str, expected: type[Draft], *,
        additional_prompt: str, taxonomy: dict | None = None,
    ) -> Draft:
        system_prompt = f"{instructions}\n\n{prompts.UPDATE_DRAFT}"
        completion = self.client.completion_json if expected is dict else self.client.completion
        draft: Draft | None = None
        context = {"taxonomy": taxonomy} if taxonomy is not None else {}

        for chunk in chunks:
            compressed = chunk.compressed_text
            chunk_text = compressed if compressed and compressed.strip() else chunk.text
            payload = {**context, "draft": draft, "chunk": {"index": chunk.index, "text": chunk_text}}
            user_prompt = self._with_additional_prompt(json.dumps(payload, ensure_ascii=False), additional_prompt)
            draft = self._content(completion(system_prompt, user_prompt), expected)

        if draft is None:
            raise ValueError("至少需要一个论文分块")
        return draft

    def generate_metadata(self, chunks: Iterable[ExtractionChunk], *, additional_prompt: str = "") -> dict:
        return self._generate_from_chunks(chunks, prompts.METADATA, dict, additional_prompt=additional_prompt)

    def generate_classification(
        self, chunks: Iterable[ExtractionChunk], taxonomy: dict, *, additional_prompt: str = "",
    ) -> dict:
        if not isinstance(taxonomy, dict):
            raise TypeError("taxonomy 必须为字典")
        return self._generate_from_chunks(
            chunks, prompts.CLASSIFICATION, dict, additional_prompt=additional_prompt, taxonomy=taxonomy,
        )

    def generate_rough_summary(self, chunks: Iterable[ExtractionChunk], *, additional_prompt: str = "") -> str:
        return self._generate_from_chunks(chunks, prompts.ROUGH_SUMMARY, str, additional_prompt=additional_prompt)

    def generate_detailed_summary(self, chunks: Iterable[ExtractionChunk], *, additional_prompt: str = "") -> str:
        return self._generate_from_chunks(chunks, prompts.DETAILED_SUMMARY, str, additional_prompt=additional_prompt)

    def generate_all(
        self, chunks: Iterable[ExtractionChunk], taxonomy: dict, *, additional_prompt: str = "",
    ) -> GeneratedPaperContent:
        if not isinstance(taxonomy, dict):
            raise TypeError("taxonomy 必须为字典")
        draft = self._generate_from_chunks(
            chunks, prompts.GENERATE_ALL, dict, additional_prompt=additional_prompt, taxonomy=taxonomy,
        )
        metadata = draft.get("metadata")
        classification = draft.get("classification")
        rough_summary = draft.get("rough_summary")
        detailed_summary = draft.get("detailed_summary")
        return GeneratedPaperContent(
            metadata=metadata if isinstance(metadata, dict) else None,
            classification=classification if isinstance(classification, dict) else None,
            rough_summary=rough_summary if isinstance(rough_summary, str) else None,
            detailed_summary=detailed_summary if isinstance(detailed_summary, str) else None,
        )
