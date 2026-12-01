# floormon/floors — floor model and validator
# Exposes validate_floor and validate_building for the rest of the system.
from .validator import validate_floor, validate_building, ValidationResult

__all__ = ["validate_floor", "validate_building", "ValidationResult"]
