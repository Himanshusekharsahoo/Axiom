"""AXIOM Engine Contracts & Data Structures.

Normalized request, result, event, and engine type representations.
Independent of Stanford STORM and DSPy.
"""

import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Union

from app.engine.contracts.exceptions import (
    EngineValidationError,
)


class EngineType(str, Enum):
    """Supported research engine variants."""

    NATIVE = "native"
    STORM = "storm"
    CO_STORM = "co_storm"

    @classmethod
    def from_string(cls, value: Union[str, "EngineType"]) -> "EngineType":
        """Parse engine type string case-insensitively with alias support."""
        if isinstance(value, EngineType):
            return value
        cleaned = value.strip().lower().replace("-", "_")
        if cleaned in ("native", "axiom", "axiom_native"):
            return cls.NATIVE
        if cleaned in ("storm", "storm_wiki", "stormwiki"):
            return cls.STORM
        if cleaned in ("co_storm", "costorm", "collaborative_storm"):
            return cls.CO_STORM
        raise ValueError(
            f"Unsupported engine type: '{value}'. Expected 'native', 'storm', or 'co_storm'."
        )


class ResearchStatus(str, Enum):
    """Lifecycle status of a research job."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class ResearchEvent:
    """Normalized progress or state transition event emitted during research execution."""

    event_type: str
    stage: str
    message: str
    timestamp: float = field(default_factory=time.time)
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert event to dictionary."""
        return asdict(self)


@dataclass
class ResearchRequest:
    """Standardized input parameters for initiating a research workflow."""

    topic: str
    engine_type: EngineType = EngineType.STORM
    output_dir: Optional[str] = None
    ground_truth_url: str = ""

    # STORM execution stage flags
    do_research: bool = True
    do_generate_outline: bool = True
    do_generate_article: bool = True
    do_polish_article: bool = True
    remove_duplicate: bool = False

    # Retrieval and Search hyperparameters
    search_top_k: int = 3
    retrieve_top_k: int = 3
    max_perspective: int = 3
    max_conv_turn: int = 3
    max_thread_num: int = 3
    max_search_queries_per_turn: int = 2

    # Co-STORM collaborative parameters
    warmstart_max_num_experts: int = 2
    total_conv_turn: int = 3
    user_utterances: Optional[List[str]] = None
    warm_start: bool = True

    # Internal AXIOM native engine integration flags (internal opt-in only)
    enable_native_perspective_discovery: bool = False

    # Metadata and backward-compatibility parameters
    metadata: Dict[str, Any] = field(default_factory=dict)
    extra_args: Optional[Dict[str, Any]] = None

    def __post_init__(self):
        """Coerce engine_type from string if necessary and synchronize metadata aliases."""
        if not isinstance(self.engine_type, EngineType):
            self.engine_type = EngineType.from_string(self.engine_type)

        if self.extra_args is not None and not self.metadata:
            self.metadata = dict(self.extra_args)
        elif self.metadata and self.extra_args is None:
            self.extra_args = dict(self.metadata)

    def validate(self) -> None:
        """Validate request parameters before execution."""
        if not self.topic or not isinstance(self.topic, str) or not self.topic.strip():
            raise EngineValidationError("Research topic must be a non-empty string.")

        def _validate_positive_int(field_name: str, val: Any) -> None:
            if type(val) is bool or not isinstance(val, int) or val < 1:
                raise EngineValidationError(
                    f"'{field_name}' must be a positive integer >= 1 (got {val!r} of type {type(val).__name__})."
                )

        _validate_positive_int("search_top_k", self.search_top_k)
        _validate_positive_int("retrieve_top_k", self.retrieve_top_k)
        _validate_positive_int("max_thread_num", self.max_thread_num)
        _validate_positive_int("max_perspective", self.max_perspective)
        _validate_positive_int("max_conv_turn", self.max_conv_turn)
        _validate_positive_int("max_search_queries_per_turn", self.max_search_queries_per_turn)
        _validate_positive_int("warmstart_max_num_experts", self.warmstart_max_num_experts)

        if not isinstance(self.enable_native_perspective_discovery, bool):
            raise EngineValidationError(
                f"'enable_native_perspective_discovery' must be a boolean (got {self.enable_native_perspective_discovery!r} of type {type(self.enable_native_perspective_discovery).__name__})."
            )

        if self.engine_type == EngineType.STORM:
            if not any(
                [
                    self.do_research,
                    self.do_generate_outline,
                    self.do_generate_article,
                    self.do_polish_article,
                ]
            ):
                raise EngineValidationError(
                    "At least one STORM stage flag must be True (do_research, do_generate_outline, do_generate_article, or do_polish_article)."
                )
        elif self.engine_type == EngineType.CO_STORM:
            _validate_positive_int("total_conv_turn", self.total_conv_turn)
        elif self.engine_type == EngineType.NATIVE:
            pass


@dataclass
class ResearchResult:
    """Standardized, engine-agnostic output structure of a research execution."""

    topic: str
    engine_type: str
    status: ResearchStatus
    article_text: str = ""
    raw_article_text: Optional[str] = None
    outline: Optional[Union[str, Dict[str, Any]]] = None
    references: Dict[str, Any] = field(default_factory=dict)
    conversation_log: List[Dict[str, Any]] = field(default_factory=list)
    mindmap_tree: Optional[Dict[str, Any]] = None
    output_dir: Optional[str] = None
    generated_files: List[str] = field(default_factory=list)
    llm_call_count: int = 0
    execution_time_seconds: float = 0.0
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    # Backward-compatible property aliases
    @property
    def conversation_history(self) -> List[Dict[str, Any]]:
        """Compatibility alias for conversation_log."""
        return self.conversation_log

    @conversation_history.setter
    def conversation_history(self, val: List[Dict[str, Any]]):
        self.conversation_log = val

    @property
    def knowledge_base_state(self) -> Optional[Dict[str, Any]]:
        """Compatibility alias for mindmap_tree."""
        return self.mindmap_tree

    @knowledge_base_state.setter
    def knowledge_base_state(self, val: Optional[Dict[str, Any]]):
        self.mindmap_tree = val

    @property
    def error_message(self) -> Optional[str]:
        """Compatibility alias for error."""
        return self.error

    @error_message.setter
    def error_message(self, val: Optional[str]):
        self.error = val

    def to_dict(self) -> Dict[str, Any]:
        """Convert result to dictionary with enum serialization and compatibility keys."""
        d = asdict(self)
        d["status"] = self.status.value if isinstance(self.status, ResearchStatus) else str(self.status)
        # Populate dual compatibility keys in dictionary representation
        d["conversation_history"] = d.get("conversation_log", [])
        d["knowledge_base_state"] = d.get("mindmap_tree", None)
        d["error_message"] = d.get("error", None)
        return d

    def is_success(self) -> bool:
        """Check if research completed successfully."""
        return self.status == ResearchStatus.COMPLETED
