"""Amazon Bedrock provider (Converse API with invoke_model compatibility).

Authentication uses the boto3 default credential chain - on EC2 this is the
instance IAM role, so there is NO static API key. Uses the model-agnostic
``converse`` API when available (supporting Amazon Nova, Anthropic Claude, and
cross-region inference profiles such as ``apac.amazon.nova-lite-v1:0``), and
falls back to ``invoke_model`` for legacy/stubbed clients.
"""

from __future__ import annotations

import asyncio
import json

from app.ai.base import (
    AIProvider,
    AISuggestion,
    ProviderError,
    ProviderRefusal,
    ProviderUnavailable,
)
from app.ai.prompt import PromptContext, build_prompt, parse_response

_UNAVAILABLE_ERROR_CODES = {
    "ThrottlingException",
    "TooManyRequestsException",
    "ServiceUnavailableException",
    "ServiceUnavailable",
    "InternalServerException",
    "InternalFailure",
    "ModelTimeoutException",
    "ModelNotReadyException",
    "ModelStreamErrorException",
}
_MODEL_UNAVAILABLE_CODES = {
    "ResourceNotFoundException",
    "ModelNotReadyException",
}


class BedrockProvider(AIProvider):
    """Bedrock provider backed by ``bedrock-runtime``."""

    name = "bedrock"

    def is_configured(self) -> bool:
        return bool(self.settings.BEDROCK_REGION and self.settings.BEDROCK_MODEL_ID)

    def _client(self):
        import boto3

        return boto3.client("bedrock-runtime", region_name=self.settings.BEDROCK_REGION)

    def _invoke(self, prompt: str) -> dict:
        """Synchronous boto3 call executed in a worker thread."""
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            client = self._client()
            if hasattr(client, "converse"):
                resp = client.converse(
                    modelId=self.settings.BEDROCK_MODEL_ID,
                    messages=[{"role": "user", "content": [{"text": prompt}]}],
                    inferenceConfig={"maxTokens": 1024, "temperature": 0.1},
                )
                stop_reason = resp.get("stopReason", "")
                msg_content = (resp.get("output") or {}).get("message", {}).get("content") or []
                return {
                    "stop_reason": "refusal" if stop_reason == "guardrail_intervened" else stop_reason,
                    "content": [
                        {"type": "text", "text": block["text"]}
                        for block in msg_content
                        if isinstance(block, dict) and "text" in block
                    ],
                }

            body = json.dumps(
                {
                    "anthropic_version": "bedrock-2023-05-31",
                    "max_tokens": 1024,
                    "temperature": 0.1,
                    "messages": [{"role": "user", "content": prompt}],
                }
            )
            response = client.invoke_model(
                modelId=self.settings.BEDROCK_MODEL_ID,
                body=body,
                contentType="application/json",
                accept="application/json",
            )
        except ClientError as exc:
            err_info = exc.response.get("Error", {})
            code = err_info.get("Code", "")
            msg = str(err_info.get("Message", ""))
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
            if (
                code in _UNAVAILABLE_ERROR_CODES
                or code in _MODEL_UNAVAILABLE_CODES
                or (isinstance(status, int) and status >= 500)
                or status == 429
                or (code == "AccessDeniedException" and "currently being verified" in msg.lower())
            ):
                raise ProviderUnavailable(f"bedrock {code or status}") from exc
            if code == "AccessDeniedException":
                raise ProviderError(f"bedrock {code}") from exc
            raise ProviderError(f"bedrock {code or status}") from exc
        except BotoCoreError as exc:
            raise ProviderUnavailable(f"bedrock transport: {type(exc).__name__}") from exc

        raw = response.get("body")
        payload = raw.read() if hasattr(raw, "read") else raw
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8")
        return json.loads(payload)

    async def suggest(self, context: PromptContext) -> AISuggestion:
        prompt = build_prompt(context)
        data = await asyncio.to_thread(self._invoke, prompt)

        if data.get("stop_reason") == "refusal":
            raise ProviderRefusal("bedrock model refused the request")

        blocks = data.get("content") or []
        text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        if not text.strip():
            raise ProviderError("bedrock returned empty content")

        try:
            suggested_sql, explanation, optimizations = parse_response(text, self.name)
        except ValueError as exc:
            raise ProviderError(str(exc)) from exc

        return AISuggestion(
            suggested_sql=suggested_sql,
            explanation=explanation,
            optimizations=optimizations,
            provider=self.name,
        )
