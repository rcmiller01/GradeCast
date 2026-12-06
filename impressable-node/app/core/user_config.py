import json
import os
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import JSON, Column, Float, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from app.core.type_guards import FloatNotBool

# Database setup
DB_PATH = Path.home() / ".impressable" / "config.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


class UserConfigModel(Base):
    __tablename__ = "user_config"
    id = Column(Integer, primary_key=True, index=True)
    mode = Column(String, default="paranoid")
    pricing_settings = Column(JSON, default={})
    thresholds = Column(JSON, default={})


# Initialize DB
Base.metadata.create_all(bind=engine)


# Pydantic Models for API
class PricingSettings(BaseModel):
    press_cost: FloatNotBool = 0.0
    grading_fee: FloatNotBool = 0.0
    min_roi_threshold: FloatNotBool = 0.0


class ThresholdSettings(BaseModel):
    defect_confidence_min: FloatNotBool = 0.4
    pressability_confidence_min: FloatNotBool = 0.5


class UserConfig(BaseModel):
    mode: str = "paranoid"  # paranoid | anonymous | power
    pricing_settings: PricingSettings = PricingSettings()
    thresholds: ThresholdSettings = ThresholdSettings()


class UserConfigStore:
    def __init__(self, db: Session):
        self.db = db

    def get_config(self) -> UserConfig:
        db_config = self.db.query(UserConfigModel).first()
        if not db_config:
            # Create default
            default_config = UserConfig()
            db_config = UserConfigModel(
                mode=default_config.mode,
                pricing_settings=default_config.pricing_settings.model_dump(),
                thresholds=default_config.thresholds.model_dump(),
            )
            self.db.add(db_config)
            self.db.commit()
            self.db.refresh(db_config)

        return UserConfig(
            mode=db_config.mode,
            pricing_settings=PricingSettings(**db_config.pricing_settings),
            thresholds=ThresholdSettings(**db_config.thresholds),
        )

    def update_config(self, updates: UserConfig) -> UserConfig:
        db_config = self.db.query(UserConfigModel).first()
        if not db_config:
            # Should exist from get_config, but handle anyway
            self.get_config()
            db_config = self.db.query(UserConfigModel).first()

        db_config.mode = updates.mode
        db_config.pricing_settings = updates.pricing_settings.model_dump()
        db_config.thresholds = updates.thresholds.model_dump()

        self.db.commit()
        self.db.refresh(db_config)

        return UserConfig(
            mode=db_config.mode,
            pricing_settings=PricingSettings(**db_config.pricing_settings),
            thresholds=ThresholdSettings(**db_config.thresholds),
        )
