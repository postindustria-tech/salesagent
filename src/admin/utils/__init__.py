"""Admin utilities package."""

# Export decorator
from src.admin.utils.audit_decorator import log_admin_action

# Export all helper functions
from src.admin.utils.helpers import (
    LimitedResult,
    approve_media_buy_through_writer,
    approve_media_buy_update_through_writer,
    execute_limited,
    flash_media_buy_created,
    get_custom_targeting_mappings,
    get_tenant_config_from_db,
    is_admin_production,
    is_super_admin,
    is_tenant_admin,
    parse_json_config,
    reject_workflow_step_once,
    require_auth,
    require_tenant_access,
    translate_custom_targeting,
    validate_gam_network_response,
    validate_gam_user_response,
)

__all__ = [
    "approve_media_buy_through_writer",
    "flash_media_buy_created",
    "approve_media_buy_update_through_writer",
    "reject_workflow_step_once",
    # Decorator
    "log_admin_action",
    # Auth/authorization functions
    "is_admin_production",
    "is_super_admin",
    "is_tenant_admin",
    "require_auth",
    "require_tenant_access",
    # Utility functions
    "parse_json_config",
    "get_tenant_config_from_db",
    "validate_gam_network_response",
    "validate_gam_user_response",
    "get_custom_targeting_mappings",
    "translate_custom_targeting",
    # Query helpers
    "LimitedResult",
    "execute_limited",
]
