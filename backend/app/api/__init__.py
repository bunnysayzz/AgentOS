"""API router - aggregates all domain routers."""

from fastapi import APIRouter

from app.core.config import settings

from app.api.auth import router as auth_router
from app.api.admin import router as admin_router
from app.api.hosted import router as hosted_router
from app.api.users import router as users_router
from app.api.workspaces import router as workspaces_router
from app.api.agents import router as agents_router, templates_router
from app.api.agent_runs import router as agent_runs_router
from app.api.agent_runs import workspace_runs_router
from app.api.tools import router as tools_router
from app.api.mcp import router as mcp_router
from app.api.prompts import router as prompts_router
from app.api.workflows import router as workflows_router
from app.api.memory import router as memory_router
from app.api.secrets import router as secrets_router
from app.api.artifacts import router as artifacts_router
from app.api.execution_graphs import recent_router as execution_graphs_recent_router
from app.api.execution_graphs import router as execution_graphs_router
from app.api.telemetry import router as telemetry_router
from app.api.provider_configs import router as provider_configs_router
from app.api.api_keys import router as api_keys_router
from app.api.gallery import router as gallery_router
from app.api.webhooks import router as webhooks_router
from app.api.workflow_forms import router as workflow_forms_router
from app.api.dashboard import router as dashboard_router
from app.api.demo import router as demo_router
from app.api.budgets import router as budgets_router
from app.api.outbound_webhooks import router as outbound_webhooks_router
from app.api.webhook_debugger import router as webhook_debugger_router
from app.api.evaluations import router as evaluations_router
from app.api.iac import router as iac_router
from app.api.ab_testing import router as ab_testing_router
from app.api.team import router as team_router
from app.api.team import invites_router
from app.api.teams import router as agent_teams_router
from app.api.orchestrators import router as orchestrators_router
from app.api.run_schedules import router as run_schedules_router
from app.api.workspace_providers import router as workspace_providers_router
from app.api.custom_mcp import router as custom_mcp_router
from app.api.connectors import oauth_router as connectors_oauth_router
from app.api.connectors import router as connectors_router
from app.api.trash import router as trash_router
from app.api.knowledge import router as knowledge_router
from app.api.agent_improvements import router as agent_improvements_router
from app.api.logs import router as logs_router
from app.api.skills import router as skills_router
from app.api.governance import router as governance_router
from app.api.approvals import router as approvals_router
from app.api.quality import router as quality_router

router = APIRouter()

# Include sub-routers
router.include_router(auth_router)
router.include_router(admin_router)
router.include_router(hosted_router)
router.include_router(api_keys_router)
router.include_router(gallery_router)
router.include_router(users_router)
router.include_router(workspaces_router)
router.include_router(agents_router)
router.include_router(agent_runs_router)
router.include_router(workspace_runs_router)
router.include_router(templates_router)
router.include_router(tools_router)
router.include_router(mcp_router)
router.include_router(provider_configs_router)
router.include_router(prompts_router)
router.include_router(workflows_router)
router.include_router(memory_router)
router.include_router(secrets_router)
router.include_router(artifacts_router)
router.include_router(execution_graphs_router)
router.include_router(execution_graphs_recent_router)
router.include_router(telemetry_router)
router.include_router(webhooks_router)
router.include_router(workflow_forms_router)
router.include_router(dashboard_router)
router.include_router(demo_router)
router.include_router(budgets_router)
router.include_router(outbound_webhooks_router)
router.include_router(webhook_debugger_router)
router.include_router(evaluations_router)
router.include_router(iac_router)
router.include_router(ab_testing_router)
router.include_router(team_router)
router.include_router(invites_router)
router.include_router(agent_teams_router)
router.include_router(orchestrators_router)
router.include_router(run_schedules_router)
router.include_router(workspace_providers_router)
router.include_router(custom_mcp_router)
router.include_router(connectors_router)
router.include_router(connectors_oauth_router)
router.include_router(trash_router)
router.include_router(knowledge_router)
router.include_router(agent_improvements_router)
router.include_router(logs_router)
router.include_router(skills_router)
router.include_router(governance_router)
router.include_router(approvals_router)
router.include_router(quality_router)


@router.get("/")
async def root():
    """API root - returns service information."""
    return {
        "service": "AgentOS API",
        "version": settings.VERSION,
        "docs": "/docs",
    }
