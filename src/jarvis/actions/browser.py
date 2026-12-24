"""Opening web addresses in the default browser."""

from typing import Any

from pydantic import Field, HttpUrl, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.windows import OSBackend
from jarvis.safety.policy import RiskTier


def open_url_spec(backend: OSBackend) -> ToolSpec[Any]:
    class OpenUrlParams(ToolParams):
        url: HttpUrl = Field(description="Full address starting with https:// or http://")

        @field_validator("url")
        @classmethod
        def _refuse_login(cls, value: HttpUrl) -> HttpUrl:
            # "https://bank.com@evil.com" opens evil.com.
            if value.username is not None or value.password is not None:
                raise ValueError("must not contain a user name or password")
            return value

    def run(params: OpenUrlParams) -> ActionResult:
        backend.open_with_default_app(str(params.url))
        return ActionResult(ok=True, message=f"Asked Windows to open {params.url.host}.")

    return ToolSpec(
        name="open_url",
        description="Open a web address in the default browser.",
        params=OpenUrlParams,
        tier=RiskTier.LOW,
        handler=run,
        # Only the site counts, because the rest of an address can carry data out.
        subject=lambda params: params.url.host,
        named_by="the site",
        irreversible="The website learns this address, which cannot be taken back.",
    )
