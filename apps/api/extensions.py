
"""Shared Flask extension instances."""

from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_jwt_extended import JWTManager


# Database ORM
db = SQLAlchemy()

# Database migration management
migrate = Migrate()

# JWT authentication and token management
jwt = JWTManager()
