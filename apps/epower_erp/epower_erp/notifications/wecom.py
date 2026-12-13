from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from epower_erp.notifications.base import DeliveryResult, execute_with_retry_and_dedup
from epower_erp.rules.reminders import CHANNEL_WECOM, ReminderMessage, render_wecom_payload

HttpPostFn = Callable[[str, dict[str, Any]], tuple[int, str]]


def _default_http_post(url: str, payload: dict[str, Any]) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        return int(resp.status), resp.read().decode("utf-8", errors="replace")


class WeComWebhookChannel:
    """WeCom group bot Webhook adapter with errcode check, retries, and dedup guard."""

    channel_name: str = CHANNEL_WECOM

    def __init__(self, *, http_post: HttpPostFn | None = None) -> None:
        self._http_post: HttpPostFn = http_post or _default_http_post
        self.sent_dedup_keys: set[str] = set()

    def send(
        self,
        *,
        targets: Sequence[str],
        message: ReminderMessage,
        max_retries: int = 2,
    ) -> DeliveryResult:
        urls = [u.strip() for u in targets if u.strip()]
        if not urls:
            return DeliveryResult(
                channel=self.channel_name,
                target="",
                success=False,
                error_message="未配置企业微信群机器人 Webhook",
            )

        payload = render_wecom_payload(message)
        summary = str(payload["markdown"]["content"])

        def _dispatch() -> None:
            for webhook_url in urls:
                status_code, resp_text = self._http_post(webhook_url, payload)
                if status_code >= 400:
                    raise RuntimeError(f"WeCom Webhook HTTP {status_code}: {resp_text}")
                if resp_text:
                    parsed = json.loads(resp_text)
                    if isinstance(parsed, dict) and int(parsed.get("errcode", 0)) != 0:
                        raise RuntimeError(
                            f"WeCom Webhook errcode={parsed.get('errcode')}: "
                            f"{parsed.get('errmsg', '')}"
                        )

        return execute_with_retry_and_dedup(
            channel_name=self.channel_name,
            targets=urls,
            dedup_key=message.dedup_key,
            sent_dedup_keys=self.sent_dedup_keys,
            max_retries=max_retries,
            summary=summary,
            attempt_fn=_dispatch,
        )
