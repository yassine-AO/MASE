"""Keep local live credentials and pricing out of the offline suite."""

import os

# Set before collection because importing the FastAPI app loads .env.
os.environ.update(
    LLM_PROVIDER="mock", LLM_MODEL="mock-llm-v1", LLM_API_KEY="",
    SEARCH_PROVIDER="mock", TAVILY_ALLOW_KEYLESS="false", TAVILY_API_KEY="",
    SEARCH_MAX_RETRIES="1", RESEARCH_RERANK_E5="0", RESEARCH_REVIEW_MODEL="",
    MASE_TOOL_PRICING_JSON="[]", MASE_LLM_PRICING_JSON="[]",
)
