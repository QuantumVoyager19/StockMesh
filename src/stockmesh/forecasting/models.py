from sklearn.ensemble import RandomForestRegressor


def build_estimators():
    """Create modest CPU-friendly models with fixed random seeds."""
    from xgboost import XGBRegressor

    return {
        "random_forest": RandomForestRegressor(
            n_estimators=80,
            max_features=0.9,
            min_samples_leaf=2,
            n_jobs=-1,
            random_state=42,
        ),
        "xgboost": XGBRegressor(
            n_estimators=160,
            max_depth=5,
            learning_rate=0.05,
            subsample=0.9,
            colsample_bytree=0.9,
            objective="reg:squarederror",
            tree_method="hist",
            n_jobs=-1,
            random_state=42,
            verbosity=0,
        ),
    }
