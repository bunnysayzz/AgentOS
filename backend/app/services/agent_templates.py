"""Curated agent templates for one-click agent creation.

Templates give new users a proven starting point: a tuned system prompt,
a sensible default model, and a description that explains what to attach
(tools, secrets, memory) once the agent exists.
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
    },
    {
        "id": "data-analyst",
        "name": "Data Analyst",
        "description": "Turns raw data into clear insights: summaries, numbers, and recommendations you can act on.",
        "system_prompt": TEMPLATE_PROMPTS["data-analyst"],
        "model_provider": "openai",
        "model_name": DEFAULT_MODEL,
    },
    {
        "id": "content-writer",
        "name": "Content Writer",
        "description": "Drafts blog posts, emails, and docs in a consistent, engaging brand voice.",
        "system_prompt": TEMPLATE_PROMPTS["content-writer"],
        "model_provider": "anthropic",
        "model_name": "claude-3-5-sonnet",
    },
    {
        "id": "code-reviewer",
        "name": "Code Reviewer",
        "description": "Reviews code for bugs, security issues, and style regressions before merge.",
        "system_prompt": TEMPLATE_PROMPTS["code-reviewer"],
        "model_provider": "anthropic",
        "model_name": "claude-3-5-sonnet",
    },
    {
        "id": "research-agent",
        "name": "Research Agent",
        "description": "Gathers, summarises, and cites information for reports and briefings.",
        "system_prompt": TEMPLATE_PROMPTS["research-agent"],
        "model_provider": "google",
        "model_name": "gemini-1.5-pro",
    },
    {
        "id": "translator",
        "name": "Translator",
        "description": "Translates between languages with register and tone preserved.",
        "system_prompt": TEMPLATE_PROMPTS["translator"],
        "model_provider": "openai",
        "model_name": "gpt-4o-mini",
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
