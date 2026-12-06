"""Versioned RF-DETR checkpoint/head contracts shared by training and serving.

RF-DETR 1.5.x specialist checkpoints use a one-output class head. RF-DETR
1.8.x single-class checkpoints use a foreground-plus-background two-output
head. Loading either checkpoint under the other convention can succeed and
then silently replace the class head, so shape and tensor equality are hard
gates rather than diagnostics.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
from pathlib import Path
from typing import Any, Mapping


HEAD_TENSOR_MARKERS = ("class_embed", "enc_out_class_embed")
HEAD_TENSOR_SUFFIXES = (".weight", ".bias")
SERVING_RFDETR_VERSION = "1.5.2"
LEGACY_SINGLE_CLASS_HEAD_OUTPUTS = 1
CURRENT_SINGLE_CLASS_HEAD_OUTPUTS = 2


class RFDETRContractError(RuntimeError):
    """Raised when a checkpoint crosses a runtime/head-layout boundary."""


def installed_rfdetr_version() -> str:
    try:
        return importlib.metadata.version("rfdetr")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def assert_rfdetr_version(expected: str) -> str:
    actual = installed_rfdetr_version()
    if actual != expected:
        raise RFDETRContractError(
            f"RF-DETR runtime mismatch: expected {expected}, found {actual}"
        )
    return actual


def _checkpoint_state(checkpoint: Path | str | Mapping[str, Any]) -> Mapping[str, Any]:
    import torch

    if isinstance(checkpoint, Mapping):
        payload: Mapping[str, Any] = checkpoint
    else:
        payload = torch.load(Path(checkpoint), map_location="cpu", weights_only=False)
    state = payload.get("model") or payload.get("state_dict") or payload
    if not isinstance(state, Mapping):
        raise RFDETRContractError("checkpoint does not contain a model state mapping")
    return state


def _model_state(model: Any) -> Mapping[str, Any]:
    candidate = model
    for _ in range(3):
        if hasattr(candidate, "state_dict"):
            state = candidate.state_dict()
            if isinstance(state, Mapping):
                return state
        candidate = getattr(candidate, "model", None)
        if candidate is None:
            break
    raise RFDETRContractError("unable to locate RF-DETR model state_dict")


def class_head_tensors(state: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        str(key): tensor
        for key, tensor in state.items()
        if any(marker in str(key) for marker in HEAD_TENSOR_MARKERS)
        and str(key).endswith(HEAD_TENSOR_SUFFIXES)
    }
    if not result:
        raise RFDETRContractError("no RF-DETR class-head tensors found")
    return dict(sorted(result.items()))


def checkpoint_head_tensors(checkpoint: Path | str | Mapping[str, Any]) -> dict[str, Any]:
    return class_head_tensors(_checkpoint_state(checkpoint))


def model_head_tensors(model: Any) -> dict[str, Any]:
    return class_head_tensors(_model_state(model))


def head_layout(tensors: Mapping[str, Any]) -> dict[str, Any]:
    shapes = {key: list(value.shape) for key, value in sorted(tensors.items())}
    output_dims = sorted({int(value.shape[0]) for value in tensors.values()})
    if len(output_dims) != 1:
        raise RFDETRContractError(f"inconsistent class-head output dimensions: {output_dims}")
    return {
        "convention": (
            "legacy_single_foreground"
            if output_dims[0] == LEGACY_SINGLE_CLASS_HEAD_OUTPUTS
            else "foreground_plus_background"
            if output_dims[0] == CURRENT_SINGLE_CLASS_HEAD_OUTPUTS
            else "explicit_multiclass"
        ),
        "output_count": output_dims[0],
        "tensor_count": len(tensors),
        "tensor_shapes": shapes,
    }


def checkpoint_head_layout(checkpoint: Path | str | Mapping[str, Any]) -> dict[str, Any]:
    return head_layout(checkpoint_head_tensors(checkpoint))


def model_head_layout(model: Any) -> dict[str, Any]:
    return head_layout(model_head_tensors(model))


def _tensor_digest(tensor: Any) -> str:
    import torch

    value = tensor.detach().cpu().contiguous()
    byte_view = value.view(torch.uint8).numpy().tobytes()
    return hashlib.sha256(byte_view).hexdigest()


def assert_head_shape(model: Any, expected_outputs: int) -> dict[str, Any]:
    layout = model_head_layout(model)
    if int(layout["output_count"]) != int(expected_outputs):
        raise RFDETRContractError(
            f"RF-DETR class-head shape mismatch: expected {expected_outputs} outputs, "
            f"found {layout['output_count']}"
        )
    return layout


def assert_checkpoint_head_shape(
    checkpoint: Path | str | Mapping[str, Any], expected_outputs: int
) -> dict[str, Any]:
    layout = checkpoint_head_layout(checkpoint)
    if int(layout["output_count"]) != int(expected_outputs):
        raise RFDETRContractError(
            f"RF-DETR checkpoint head mismatch: expected {expected_outputs} outputs, "
            f"found {layout['output_count']}"
        )
    return layout


def assert_head_tensor_equality(
    model: Any, checkpoint: Path | str | Mapping[str, Any]
) -> dict[str, Any]:
    import torch

    expected = checkpoint_head_tensors(checkpoint)
    actual = model_head_tensors(model)
    if set(actual) != set(expected):
        raise RFDETRContractError(
            "RF-DETR class-head key mismatch: "
            f"missing={sorted(set(expected) - set(actual))}, "
            f"unexpected={sorted(set(actual) - set(expected))}"
        )
    digests: dict[str, str] = {}
    for key in expected:
        if actual[key].shape != expected[key].shape:
            raise RFDETRContractError(
                f"RF-DETR class-head tensor {key} shape changed: "
                f"{tuple(expected[key].shape)} -> {tuple(actual[key].shape)}"
            )
        if not torch.equal(actual[key].detach().cpu(), expected[key].detach().cpu()):
            raise RFDETRContractError(
                f"RF-DETR class-head tensor {key} is not byte-equal to the checkpoint"
            )
        digests[key] = _tensor_digest(actual[key])
    return {
        "assertion": "all_class_head_tensors_byte_equal",
        "passed": True,
        "layout": head_layout(actual),
        "tensor_sha256": digests,
    }


def assert_loaded_checkpoint_contract(
    model: Any,
    checkpoint: Path | str | Mapping[str, Any],
    *,
    expected_outputs: int,
    require_tensor_equality: bool,
) -> dict[str, Any]:
    checkpoint_layout = assert_checkpoint_head_shape(checkpoint, expected_outputs)
    model_layout = assert_head_shape(model, expected_outputs)
    equality = (
        assert_head_tensor_equality(model, checkpoint)
        if require_tensor_equality
        else None
    )
    return {
        "checkpoint_head_layout": checkpoint_layout,
        "loaded_head_layout": model_layout,
        "tensor_equality": equality,
    }
