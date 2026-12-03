"""Shared API and Worker binding for the personal credential vault."""

import base64
import hmac

from cryptography.fernet import Fernet

from app.agents.errors import AgentError


def material(settings):
    dedicated = settings.hosted_model_encryption_key.get_secret_value()
    encoded = dedicated or settings.external_agent_self_service_key.get_secret_value()
    if not encoded:
        raise AgentError("hosted_vault_unavailable", "管理员需要配置个人模型凭据加密密钥。", 503)
    try:
        key = base64.b64decode(encoded.encode("ascii"), altchars=b"-_", validate=True)
        if len(key) != 32:
            raise ValueError("invalid key length")
    except ValueError:
        raise AgentError("hosted_vault_unavailable", "个人模型凭据加密配置无效。", 503) from None
    return (
        key if dedicated else hmac.digest(key, b"agentchaos:hosted-model-credentials:v1", "sha256")
    )


def cipher(settings):
    return Fernet(base64.urlsafe_b64encode(material(settings)))


def binding(settings):
    try:
        key = material(settings)
    except AgentError:
        return None
    return hmac.digest(key, b"agentchaos:hosted-vault-runtime-binding:v1", "sha256").hex()
