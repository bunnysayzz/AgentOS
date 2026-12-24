"""Curated agent templates for one-click agent creation.

Templates give new users a proven starting point: a tuned system prompt,
a sensible default model, and the real builtin tools the job needs,
bound at creation so a one-click agent in a Personal workspace can
actually do the work instead of only describing it. ``tool_slugs``
name public builtin tools (seeded on demand, no credentials);
``knowledge_enabled`` turns on cited workspace-knowledge retrieval.
"""

from app.core.deployment import DEFAULT_MODEL
from app.services.preset_prompts import TEMPLATE_PROMPTS

AGENT_TEMPLATES: list[dict] = [
    {
        "id": "support-agent",
        "name": "Support Agent",
        "description": "Answers customer questions with a friendly, accurate tone. Attach your knowledge base or docs tool to ground it.",
        "system_prompt": TEMPLATE_PROMPTS["support-agent"],
        "model_provider": "openai",
        "model_name": DEFAULT_MODEL,
        "tool_slugs": ["calculator"],
        "knowledge_enabled": True,
    },
    {
        "id": "data-analyst",
        "name": "Data Analyst",
        "description": "Turns raw data into clear insights: summaries, numbers, and recommendations you can act on.",
        "system_prompt": TEMPLATE_PROMPTS["data-analyst"],
        "model_provider": "openai",
        "model_name": DEFAULT_MODEL,
        "tool_slugs": ["calculator", "json-formatter"],
        "knowledge_enabled": False,
    },
    {
        "id": "content-writer",
        "name": "Content Writer",
        "description": "Drafts blog posts, emails, and docs in a consistent, engaging brand voice.",
        "system_prompt": TEMPLATE_PROMPTS["content-writer"],
        "model_provider": "anthropic",
        "model_name": "claude-3-5-sonnet",
        "tool_slugs": ["word-counter", "json-formatter"],
        "knowledge_enabled": False,
    },
    {
        "id": "code-reviewer",
        "name": "Code Reviewer",
        "description": "Reviews code for bugs, security issues, and style regressions before merge.",
        "system_prompt": TEMPLATE_PROMPTS["code-reviewer"],
        "model_provider": "anthropic",
        "model_name": "claude-3-5-sonnet",
        "tool_slugs": ["github-search", "write-code"],
        "knowledge_enabled": False,
    },
    {
        "id": "research-agent",
        "name": "Research Agent",
        "description": "Gathers, summarises, and cites information for reports and briefings.",
        "system_prompt": TEMPLATE_PROMPTS["research-agent"],
        "model_provider": "google",
        "model_name": "gemini-1.5-pro",
        "tool_slugs": ["web-search", "web-extract"],
        "knowledge_enabled": True,
    },
    {
        "id": "translator",
        "name": "Translator",
        "description": "Translates between languages with register and tone preserved.",
        "system_prompt": TEMPLATE_PROMPTS["translator"],
        "model_provider": "openai",
        "model_name": "gpt-4o-mini",
        "tool_slugs": ["word-counter"],
        "knowledge_enabled": False,
    },
]


def list_templates() -> list[dict]:
    """Return the full template catalog."""
    return AGENT_TEMPLATES


def get_template(template_id: str) -> dict | None:
    """Fetch one template by id, or None if unknown."""
    for template in AGENT_TEMPLATES:
        if template["id"] == template_id:
            return template
    return None
