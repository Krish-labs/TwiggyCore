"""Stage 6 evaluation harness (Phase 1 direct MCP baseline).

This package contains provider-independent evaluation models, fixture loading,
assertions, execution, and reporting. It intentionally does not contain an LLM
or conversational agent.
"""

from backend.app.evaluation.models import EXACT_MCP_TOOLS

__all__ = ["EXACT_MCP_TOOLS"]
