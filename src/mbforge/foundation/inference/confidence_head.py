"""Recognition-confidence head for MolParser (frozen-backbone MLP).

Scores how likely a recognition is correct, from features of the same decode
pass: decoder final-state mean pool, encoder mean pool, and token-logprob
statistics. Trained offline on prediction/human-label agreement; the head is
an optional local asset (``MolParser-Confidence/head.pt``) — when absent every
score is ``None`` and callers behave exactly as before.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

_HEAD: Any = None
_LOAD_TRIED = False


def load_head(path: str | Path) -> Any:
    """Load the MLP head + feature normalization, or raise."""
    import torch
    from torch import nn

    payload = torch.load(str(path), map_location="cpu", weights_only=True)

    class _Head(nn.Module):
        def __init__(self, d_in: int):
            super().__init__()
            self.net = nn.Sequential(
                nn.Linear(d_in, 256),
                nn.GELU(),
                nn.Dropout(0.1),
                nn.Linear(256, 64),
                nn.GELU(),
                nn.Dropout(0.1),
                nn.Linear(64, 1),
            )

        def forward(self, x):
            return self.net(x).squeeze(-1)

    head = _Head(int(payload["d_in"]))
    head.load_state_dict(payload["state"])
    head.eval()
    return {
        "head": head,
        "mu": payload["mu"],
        "sd": payload["sd"],
        "torch": torch,
    }


def get_head() -> Any:
    """Lazy-load the optional head; ``None`` when unconfigured or missing."""
    global _HEAD, _LOAD_TRIED
    if _LOAD_TRIED:
        return _HEAD
    _LOAD_TRIED = True
    try:
        from mbforge.foundation.config import load_global_config

        if not load_global_config().inference.confidence_head:
            return None
        from mbforge.foundation.inference.assets import get_resource_resolver

        path = get_resource_resolver().resolve_model_for_backend("molparser_confidence")
        if path is None:
            return None
        _HEAD = load_head(path)
        logger.info("MolParser confidence head loaded: %s", path)
    except Exception as exc:  # noqa: BLE001 - optional enrichment must never fail recognition
        logger.warning("MolParser confidence head unavailable: %s", exc)
        _HEAD = None
    return _HEAD


def reset_head() -> None:
    """Drop the cached head (tests / settings reload)."""
    global _HEAD, _LOAD_TRIED
    _HEAD = None
    _LOAD_TRIED = False


def score_captions(
    model: Any,
    processor: Any,
    images: list[Any],
    captions: list[str],
    bundle: Any,
) -> list[float]:
    """Teacher-force each caption once and score it; one forward per batch."""
    torch = bundle["torch"]
    head = bundle["head"]
    device = next(model.parameters()).device
    head = head.to(device)
    dtype = next(model.parameters()).dtype
    pixel = processor(images=[im.convert("RGB") for im in images], return_tensors="pt")[
        "pixel_values"
    ].to(device=device, dtype=dtype)
    tok = processor.tokenizer
    seqs = [tok.encode(c, add_special_tokens=False) for c in captions]
    width = max((len(s) for s in seqs), default=0) + 2
    ids = torch.tensor(
        [[0] + s + [2] + [1] * (width - len(s) - 2) for s in seqs],
        dtype=torch.long,
        device=device,
    )
    with torch.inference_mode():
        enc = model.encoder(pixel).last_hidden_state
        out = model.decoder(
            input_ids=ids,
            encoder_hidden_states=enc,
            output_hidden_states=True,
            use_cache=False,
        )
        h = out.hidden_states[-1][:, :-1].float()
        targets = ids[:, 1:]
        mask = (targets != 1).float()
        denom = mask.sum(1).clamp(min=1)
        lp = torch.log_softmax(out.logits[:, :-1].float(), dim=-1)
        tok_lp = lp.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
        m = mask.bool()
        mean_lp = (tok_lp * mask).sum(1) / denom
        min_lp = tok_lp.masked_fill(~m, 0.0).min(1).values
        std_lp = (((tok_lp - mean_lp.unsqueeze(1)) ** 2 * mask).sum(1) / denom).sqrt()
        frac_low = ((tok_lp < -0.693) & m).float().sum(1) / denom
        frac_vlow = ((tok_lp < -2.303) & m).float().sum(1) / denom
        stats = torch.stack(
            [
                mean_lp,
                min_lp,
                std_lp,
                frac_low,
                frac_vlow,
                denom / 384.0,
                tok_lp[:, 0],
                tok_lp.gather(1, (denom.long() - 1).clamp(min=0).unsqueeze(1)).squeeze(
                    1
                ),
            ],
            dim=1,
        )
        dec_mean = (h * mask.unsqueeze(-1)).sum(1) / denom.unsqueeze(-1)
        enc_mean = enc.float().mean(1)
        x = torch.cat([dec_mean, enc_mean, stats], dim=1)
        x = (x - bundle["mu"].to(x.device)) / bundle["sd"].to(x.device)
        probs = torch.sigmoid(head(x))
    return [float(p) for p in probs.cpu()]


__all__ = ["get_head", "load_head", "reset_head", "score_captions"]
