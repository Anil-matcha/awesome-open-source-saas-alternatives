"""Opt-in TypeSafe System One adapter. No network access until decide().

Talks to TypeSafe directly (`jev[:<model>]`, POST /systemone) or to the same
model through OpenRouter's Decisions API (`jev:openrouter:typesafe/jev-1.14`,
POST /decisions), so one OpenRouter key covers planner and decider.
"""

import base64
import json
import os
from time import perf_counter
from uuid import uuid4

import httpx

from .structured import answers, levels, validate


class JevDecider:
    def __init__(self, model="jev-latest", *, api_key=None, base_url="https://api.typesafe.ai/v1", openrouter=False):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # OpenRouter serves Jev as "typesafe/jev-x.y" on POST /decisions.
        self.openrouter = openrouter
        self.name = f"openrouter:{model}" if openrouter else f"typesafe:{model}"

    async def decide(self, questions, *, text="", images=(), state=None):
        if not questions:
            return []
        validate(questions)
        key = self.api_key or os.environ["OPENROUTER_API_KEY" if self.openrouter else "TYPESAFE_API_KEY"]
        start = perf_counter()
        items = {}
        for q in questions:
            item = {"instructions": q.instructions, "type": q.kind}
            if q.kind == "predicate":
                item["type"] = "noul"
            elif q.kind == "choice":
                item["criteria"] = {option: option for option in q.options}
            else:
                item["criteria"] = levels(q)
            items[q.name] = item
        evidence = {"text": text, "context": state or {}}
        body = {"model": self.model, "state": evidence, "questions": items}
        path = "systemone"
        if self.openrouter:
            # OpenRouter takes inline image parts in a `state` array.
            path = "decisions"
            body["state"] = [json.dumps(evidence)] + [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f.jpeg).decode("ascii")},
                }
                for f in images
            ]
        elif images:
            assets = {
                str(uuid4()): {
                    "type": "image",
                    "format": "jpg",
                    "data_base64": base64.b64encode(f.jpeg).decode("ascii"),
                }
                for f in images
            }
            evidence["frames"] = list(assets)
            body["assets"] = assets
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                f"{self.base_url}/{path}",
                json=body,
                headers={"Authorization": f"Bearer {key}"},
            )
            response.raise_for_status()
            rows = []
            for name, row in response.json()["answers"].items():
                if row["type"] == "noul":
                    row = {"type": "predicate", "probability": row["noul"]}
                rows.append(dict(row, name=name))
            return answers(questions, rows, self.name, start)


def create(model, config):
    if model and model.startswith("openrouter:"):
        # jev:openrouter:typesafe/jev-1.14 -> OpenRouter Decisions API
        return JevDecider(
            model.split(":", 1)[1],
            api_key=config.api_key("openrouter"),
            base_url=config.base_url("openrouter") or "https://openrouter.ai/api/v1",
            openrouter=True,
        )
    return JevDecider(
        model or "jev-latest",
        api_key=config.api_key("typesafe"),
        base_url=config.base_url("typesafe") or "https://api.typesafe.ai/v1",
    )
