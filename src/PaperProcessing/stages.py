"""读取阶段输入，执行分析并返回结果，由任务管理器发布。"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from src.config import PAPER_PROCESSING_CHUNK_CHARS
from src.RepoManager import load_papers
from src.hash_duplicate import hash_file
from . import taxonomy_buffer
from .models import (
    EXTRACTION_CHUNKS_ARTIFACT, GENERATED_CONTENT_CACHE,
    ExtractionChunk, IngestDraft, StageResult, Task, TaskAction, ValidationReport,
)
from .validation import VALIDATION_ARTIFACT, validate_draft

if TYPE_CHECKING:
    from src.RepoManager import RepoManager
    from .interfaces import ContentGenerator, PaperExtractor

logger = logging.getLogger(__name__)

_DRAFT_ARTIFACTS = {
    "metadata": "analysis/metadata.json",
    "classification": taxonomy_buffer.CLASSIFICATION_ARTIFACT,
    "rough_summary": "analysis/rough_summary.txt",
    "detailed_summary": "analysis/detailed_summary.md",
}
_EXTRACTED_MARKDOWN = "extraction/extracted.md"
_REGENERATION_INPUTS = {
    "regenerate_metadata": "metadata", "regenerate_classification": "classify",
    "regenerate_rough_summary": "rough_summary", "regenerate_detailed_summary": "detailed_summary",
}


class TaskInputs(Protocol):
    def artifact_path(self, task_id: str, path: str) -> Path: ...
    def read_artifact(self, task_id: str, path: str) -> bytes: ...
    def read_classification_buffer(self) -> dict: ...


class StageHandlers:
    def __init__(
        self, inputs: TaskInputs, repo: RepoManager, *,
        extractor: PaperExtractor | None = None, generator: ContentGenerator | None = None,
    ):
        self.inputs = inputs
        self.repo = repo
        self._extractor = extractor
        self._generator = generator

    @property
    def extractor(self) -> PaperExtractor:
        if self._extractor is None:
            from src.PDFProcessing.service import PdfProcessingService

            self._extractor = PdfProcessingService()
        return self._extractor

    @property
    def generator(self) -> ContentGenerator:
        if self._generator is None:
            from .llm_content_generator import LLMContentGenerator

            self._generator = LLMContentGenerator()
        return self._generator

    def execute(
        self, stage: str, task: Task, *, additional_prompt: str = "", retry: bool = False,
    ) -> StageResult:
        if stage == "chunk":
            return self._chunk(task)
        if stage == TaskAction.REGENERATE_CHUNK:
            return self._chunk(task, additional_prompt=additional_prompt)
        if stage in _REGENERATION_INPUTS:
            return self._generate(_REGENERATION_INPUTS[stage], task, additional_prompt, regenerate=True)
        if stage == "validate":
            report = self._validate(task)
            return StageResult(
                artifacts={VALIDATION_ARTIFACT: report.model_dump_json(indent=2)},
                error=ValueError("草稿校验未通过") if report.has_blocking_issues else None,
            )
        if stage == "ingest":
            return StageResult(ingest=self._prepare_ingest(task))
        if stage == "vectorize":
            self._execute_vector(task)
            return StageResult()

        source = self.inputs.artifact_path(task.task_id, task.source.copy_path)
        if stage == "prepare":
            if hash_file(source) != task.source.sha256:
                raise ValueError("PDF 副本哈希不一致")
            return StageResult()
        if stage == "deduplicate":
            papers, errors = load_papers(self.repo.papers_path)
            if errors:
                raise ValueError("；".join(errors))
            match = next((p["paper_id"] for p in papers if p["metadata"]["sha256"] == task.source.sha256), None)
            return StageResult(
                artifacts={"duplicate/result.json": json.dumps({"sha256": task.source.sha256, "duplicate_of": match})},
                duplicate_of=match,
            )
        if stage == "extract":
            return self._extract(task, source)
        return self._generate(stage, task, additional_prompt if retry else "", retry=retry)

    def _extract(self, task: Task, source: Path) -> StageResult:
        from src.PDFProcessing.models import ExtractOptions, PdfSource

        pdf = PdfSource(path=source, sha256=task.source.sha256)
        info = self.extractor.inspect_pdf(pdf)
        result = self.extractor.extract_document(pdf, ExtractOptions())
        if result.status != "success" or result.document is None or any(i.severity == "error" for i in result.issues):
            issues = [issue.message for issue in result.issues if issue.severity == "error"]
            detail = "；".join(issues[:3]) or f"{result.backend} 返回 {result.status}"
            raise ValueError(f"PDF 提取失败或不完整：{detail}")
        text = self.extractor.export_markdown(result.document)
        if not text.strip():
            raise ValueError("PDF 提取文本为空")
        return StageResult(artifacts={
            "extraction/pdf_info.json": info.model_dump_json(),
            "extraction/extraction.json": result.model_dump_json(),
            "extraction/quality.json": result.quality.model_dump_json() if result.quality else "{}",
            _EXTRACTED_MARKDOWN: text,
        })

    def _chunk(self, task: Task, *, additional_prompt: str = "") -> StageResult:
        text = self.inputs.read_artifact(task.task_id, _EXTRACTED_MARKDOWN).decode("utf-8")
        chunks = self.generator.compress_extraction(
            text, max_chunk_chars=PAPER_PROCESSING_CHUNK_CHARS, additional_prompt=additional_prompt,
        )
        if not chunks:
            raise ValueError("论文提取文本分块为空")
        return StageResult(artifacts={
            EXTRACTION_CHUNKS_ARTIFACT: json.dumps([asdict(chunk) for chunk in chunks], ensure_ascii=False),
        })

    def _generate(
        self, stage: str, task: Task, additional_prompt: str = "", *, retry: bool = False, regenerate: bool = False,
    ) -> StageResult:
        field = "classification" if stage == "classify" else stage
        if field not in _DRAFT_ARTIFACTS:
            raise ValueError(f"未知阶段: {stage}")

        single = retry or regenerate
        cached = {}
        if not single:
            try:
                data = json.loads(self.inputs.read_artifact(task.task_id, GENERATED_CONTENT_CACHE))
                if isinstance(data, dict):
                    cached = data
            except FileNotFoundError:
                pass
            except (UnicodeError, json.JSONDecodeError):
                logger.warning("无法读取任务 %s 的联合生成缓存，将重新生成", task.task_id)
        result = StageResult()
        is_classification = field == "classification"
        cache_hit = field in cached
        generate_all = not single and not cache_hit
        taxonomy, pending, context = {}, {}, {}
        if is_classification or generate_all:
            taxonomy = self.repo.get_taxonomy()
            pending = self.inputs.read_classification_buffer()

        if cache_hit:
            value = cached[field]
        else:
            try:
                raw_chunks = self.inputs.read_artifact(task.task_id, EXTRACTION_CHUNKS_ARTIFACT)
            except FileNotFoundError:
                if "chunk" in task.stages:
                    raise ValueError("任务缺少论文分块产物") from None
                text = self.inputs.read_artifact(task.task_id, _EXTRACTED_MARKDOWN).decode("utf-8")
                chunks = ExtractionChunk.from_text(text, max_chunk_chars=PAPER_PROCESSING_CHUNK_CHARS)
            else:
                chunks = [ExtractionChunk(**chunk) for chunk in json.loads(raw_chunks)]
            if generate_all or is_classification:
                context = taxonomy_buffer.taxonomy_with_pending(taxonomy, pending)
            if generate_all:
                result.generated_content = self.generator.generate_all(chunks, context)
                value = getattr(result.generated_content, field)
            else:
                generate = getattr(self.generator, f"generate_{field}")
                args = (chunks, context) if is_classification else (chunks,)
                value = generate(*args, additional_prompt=additional_prompt)

        try:
            if field == "metadata" and isinstance(value, dict):
                value = {**value, "original_filename": task.source.original_filename}
            elif is_classification:
                counters = dict(pending["counters"])
                value = taxonomy_buffer.buffer_classification(value, taxonomy, pending)
                if pending["counters"] != counters:
                    result.pending_taxonomy = pending
                context = taxonomy_buffer.taxonomy_with_pending(taxonomy, pending)
            report = validate_draft({field: value}, context, fields={field})
        except ValueError as error:
            result.error = error
            return result

        if report.has_blocking_issues:
            errors = "；".join(issue.message for issue in report.issues if issue.severity == "error")
            result.error = ValueError(f"{field} 阶段校验失败：{errors}")
            return result

        if field in ("metadata", "classification"):
            value = json.dumps(value, ensure_ascii=False, indent=2 if is_classification else None)
        result.artifacts[_DRAFT_ARTIFACTS[field]] = value
        if regenerate:
            try:
                previous = ValidationReport.model_validate_json(
                    self.inputs.read_artifact(task.task_id, VALIDATION_ARTIFACT),
                )
            except FileNotFoundError:
                previous = report
            else:
                if is_classification:
                    previous.issues = [
                        issue for issue in previous.issues if not (issue.field or "").startswith("proposed_")
                    ] + report.issues
            result.artifacts[VALIDATION_ARTIFACT] = previous.model_dump_json(indent=2)
        return result

    def _read_draft(self, task: Task) -> dict:
        draft = {}
        for field, path in _DRAFT_ARTIFACTS.items():
            content = self.inputs.read_artifact(task.task_id, path).decode("utf-8")
            draft[field] = json.loads(content) if path.endswith(".json") else content
        return draft

    def _validate(self, task: Task) -> ValidationReport:
        source = self.inputs.artifact_path(task.task_id, task.source.copy_path)
        draft = self._read_draft(task)
        draft["pdf_valid"] = source.is_file() and hash_file(source) == task.source.sha256
        pending = self.inputs.read_classification_buffer()
        return validate_draft(draft, taxonomy_buffer.taxonomy_with_pending(self.repo.get_taxonomy(), pending))

    def _prepare_ingest(self, task: Task) -> IngestDraft:
        if task.source.sha256 is None:
            raise ValueError("任务缺少原始 PDF 哈希")
        try:
            draft = self._read_draft(task)
            extracted_markdown = self.inputs.read_artifact(task.task_id, _EXTRACTED_MARKDOWN).decode("utf-8")
            source = self.inputs.artifact_path(task.task_id, task.source.copy_path)
            if not source.is_file():
                raise FileNotFoundError(source)
        except FileNotFoundError:
            raise ValueError("任务缺少入库所需的 PDF、提取原文、元数据、分类或总结") from None
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("任务产物不是有效的 UTF-8 文本或 JSON") from None

        classification = taxonomy_buffer.pending_as_proposals(
            draft["classification"], self.inputs.read_classification_buffer(),
        )
        return IngestDraft(
            source=source, sha256=task.source.sha256, original_filename=task.source.original_filename,
            metadata=draft["metadata"], classification=classification,
            summary=draft["rough_summary"], detailed_summary=draft["detailed_summary"],
            extracted_markdown=extracted_markdown,
        )

    def _execute_vector(self, task: Task) -> None:
        paper_id = self._vector_paper_id(task)
        from src.SemanticSearch.paper_vector_service import PaperVectorService

        try:
            with PaperVectorService(
                papers_path=self.repo.papers_path, taxonomy_path=self.repo.taxonomy_path,
                detailed_summaries_dir=self.repo.summaries_dir, vectors_dir=self.repo.vectors_dir,
            ) as service:
                results = service.create_vector(paper_id)
            if any(result["paper_id"] == paper_id and result["saved"] is True for result in results):
                return
        except Exception as error:
            logger.warning("任务向量生成失败：%s", type(error).__name__)
            raise RuntimeError("向量生成失败，可以重试") from error
        raise RuntimeError("向量生成失败，可以重试")

    def _vector_paper_id(self, task: Task) -> str:
        paper_id = task.paper_id
        if paper_id is None:
            raise ValueError("论文尚未入库")
        try:
            paper = self.repo.get_paper(paper_id)
        except KeyError:
            raise ValueError("任务关联的论文已不在资料库") from None
        if paper["metadata"]["sha256"] != task.source.sha256:
            raise ValueError("入库编号对应的论文与任务原件不一致")
        return paper_id
