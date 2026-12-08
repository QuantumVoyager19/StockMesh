import json
from pathlib import Path

from stockmesh.forecasting.models import build_estimators


def load_selected_model(model_directory: str | Path = "artifacts/models"):
    """Load a local, trusted model artifact and its metadata for inference."""
    directory = Path(model_directory)
    metadata_path = directory / "metadata.json"
    if not metadata_path.exists():
        raise FileNotFoundError(f"Model metadata not found: {metadata_path}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    method = metadata["selected_method"]
    model_file = metadata.get("model_file")
    if method == "moving_average":
        return None, metadata
    if not model_file:
        raise ValueError(f"Selected model {method} has no saved model file")
    artifact = directory / model_file
    if not artifact.is_file():
        raise FileNotFoundError(f"Model artifact not found: {artifact}")

    if method == "random_forest":
        import joblib

        model = joblib.load(artifact)
    elif method == "xgboost":
        from xgboost import XGBRegressor

        model = XGBRegressor()
        model.load_model(artifact)
    else:
        raise ValueError(f"Unsupported persisted model method: {method}")
    return model, metadata
