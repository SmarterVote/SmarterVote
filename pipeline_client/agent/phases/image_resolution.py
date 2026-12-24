"""Phase 1b: verify and resolve direct candidate image URLs."""

import time

from ..images import resolve_candidate_images
from .context import PhaseContext


async def run_image_resolution_phase(ctx: PhaseContext) -> None:
    """Verify/resolve image URLs for the selected candidates (parallel)."""
    from . import _agent_loop

    race_json = ctx.race_json
    if not ctx.step_enabled("images"):
        ctx.log("info", f"{ctx.prefix} 1b: Image resolution — SKIPPED")
        ctx.track("skip", "images")
        return

    ctx.track("start", "images")
    started = time.perf_counter()
    ctx.log("info", f"{ctx.prefix} 1b: Verifying and resolving candidate image URLs...")

    def _on_image_progress(pct: int, cand_name: str) -> None:
        ctx.track("progress", "images", pct=pct, message=f"Image Resolution: {cand_name}")

    await resolve_candidate_images(
        {
            "candidates": [
                c for c in race_json.get("candidates", []) if isinstance(c, dict) and c.get("name") in ctx.selected_name_set
            ],
            "office": race_json.get("office", ""),
            "jurisdiction": race_json.get("jurisdiction", ""),
        },
        agent_loop_fn=_agent_loop,
        model=ctx.small_model,
        image_vision_model=ctx.image_vision_model,
        on_log=ctx.on_log,
        race_id=ctx.race_id,
        max_iterations=min(ctx.max_iterations, 10),
        on_progress=_on_image_progress,
        run_budget=ctx.run_budget,
    )
    ctx.track("complete", "images", duration_ms=int((time.perf_counter() - started) * 1000), race_json=race_json)
