
"""Gold Scalper AI Flask application factory.

Central API control plane for:
- User authentication and licences
- Trading-account management
- Exness MT5 account coordination
- Exness VPS / EA connection status
- Dashboard, administration and EA configuration

Architecture:
- Render hosts this Flask API.
- Exness VPS runs the desktop MT5 terminal.
- Gold Scalper EA communicates directly with Render.
- Trading decisions remain inside the original EA.

The API does not create or provision VPS machines.
"""

import os
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, send_from_directory
from flask_cors import CORS
from sqlalchemy import text

from .config import Settings
from .extensions import db, migrate, jwt


def _normalize_database_url(database_url):
    """Normalize PostgreSQL URLs for the psycopg SQLAlchemy driver."""

    if not isinstance(database_url, str) or not database_url.strip():
        raise ValueError("database_url_required")

    database_url = database_url.strip()

    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url[len("postgres://"):]

    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url[len("postgresql://"):]

    return database_url


def _is_enabled(value):
    """Parse environment boolean values safely."""

    return str(value or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _register_blueprints(app):
    """Register the API's application blueprints."""

    from .auth.routes import bp as auth_bp
    from .accounts.routes import bp as accounts_bp
    from .trading.commands.routes import bp as command_bp
    from .agent.routes import bp as execution_worker_bp
    from .licences.routes import bp as licences_bp
    from .dashboard.routes import bp as dashboard_bp
    from .admin.routes import bp as admin_bp
    from .ea.routes import bp as ea_bp

    # Exness MT5 / Exness VPS integration.
    from .cloud_execution.routes import bp as cloud_execution_bp

    blueprints = (
        auth_bp,
        accounts_bp,
        command_bp,
        execution_worker_bp,
        licences_bp,
        dashboard_bp,
        admin_bp,
        ea_bp,
        cloud_execution_bp,
    )

    for blueprint in blueprints:
        app.register_blueprint(blueprint)


def _register_jwt_callbacks(app):
    """Register JWT revocation and session-version validation."""

    @jwt.token_in_blocklist_loader
    def is_token_revoked(jwt_header, jwt_payload):
        try:
            from .models import TokenBlocklist, User

            identity = jwt_payload.get("sub")

            if identity is None:
                return True

            try:
                user_id = int(identity)
                token_version = int(
                    jwt_payload.get("session_version", -1)
                )
            except (TypeError, ValueError, OverflowError):
                return True

            if user_id <= 0 or token_version < 0:
                return True

            user = db.session.get(User, user_id)

            if user is None:
                return True

            current_version = int(user.session_version or 0)

            if token_version != current_version:
                return True

            jti = jwt_payload.get("jti")

            if not isinstance(jti, str) or not jti.strip():
                return True

            row = TokenBlocklist.query.filter_by(jti=jti).first()

            if row is None:
                return False

            expiry = row.expires_at

            if expiry is None:
                return True

            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            else:
                expiry = expiry.astimezone(timezone.utc)

            return expiry > datetime.now(timezone.utc)

        except Exception:
            app.logger.exception("JWT blocklist check failed")
            db.session.rollback()

            # Fail closed if revocation status cannot be verified.
            return True


def _register_health_endpoints(app):
    """Register liveness and readiness endpoints."""

    @app.get("/api/health/live")
    def live():
        return jsonify(
            status="alive",
            service="gold-scalper-api",
            backend="RENDER",
            execution_provider="EXNESS_VPS",
            platform="MT5",
        ), 200

    @app.get("/api/health/ready")
    def ready():
        try:
            db.session.execute(text("SELECT 1"))

            return jsonify(
                status="ready",
                service="gold-scalper-api",
                database_connected=True,
                execution_architecture={
                    "backend": "RENDER",
                    "vps_provider": "EXNESS",
                    "terminal": "MT5",
                    "ea_communication": "DIRECT_API",
                    "trading_strategy": "RUNS_INSIDE_EXISTING_EA",
                },
                live_trading_enabled=bool(
                    app.config.get("ALLOW_LIVE_TRADING", False)
                ),
            ), 200

        except Exception:
            app.logger.exception("Database readiness check failed")
            db.session.rollback()

            return jsonify(
                status="not_ready",
                service="gold-scalper-api",
                database_connected=False,
                execution_architecture={
                    "backend": "RENDER",
                    "vps_provider": "EXNESS",
                    "terminal": "MT5",
                    "ea_communication": "DIRECT_API",
                },
                live_trading_enabled=bool(
                    app.config.get("ALLOW_LIVE_TRADING", False)
                ),
            ), 503


def _register_web_routes(app):
    """Register the main web application route."""

    @app.get("/")
    def home():
        return send_from_directory(
            app.static_folder,
            "index.html",
        )


def _register_error_handlers(app):
    """Register consistent API error responses."""

    @app.errorhandler(404)
    def not_found(error):
        return jsonify(error="not_found"), 404

    @app.errorhandler(413)
    def request_too_large(error):
        return jsonify(error="request_too_large"), 413


def _initialize_database(app, settings):
    """Initialize development tables and optionally bootstrap an admin."""

    with app.app_context():
        try:
            auto_create = _is_enabled(os.getenv("AUTO_CREATE_DB"))

            # Production schema changes must normally be applied using
            # numbered database migrations.
            if settings.app_env != "production" or auto_create:
                db.create_all()

            email = settings.bootstrap_admin_email
            password = settings.bootstrap_admin_password

            if email and password:
                from .models import User

                normalized_email = email.strip().lower()

                existing_admin = User.query.filter_by(
                    email=normalized_email
                ).first()

                if existing_admin is None:
                    user = User(
                        email=normalized_email,
                        role="admin",
                    )

                    user.set_password(password)

                    db.session.add(user)
                    db.session.commit()

            elif email or password:
                app.logger.warning(
                    "Bootstrap administrator configuration is incomplete"
                )

        except Exception:
            db.session.rollback()
            app.logger.exception(
                "Application database initialization failed"
            )
            raise


def create_app(settings=None):
    """Create and configure the Flask application."""

    s = settings or Settings()

    if s.app_env == "production":
        from .config import validate_production_settings

        validate_production_settings(s)

    database_url = _normalize_database_url(s.database_url)

    app = Flask(
        __name__,
        static_folder="../web",
        static_url_path="/",
    )

    app.config.update(
        APP_ENV=s.app_env,
        SECRET_KEY=s.secret_key,

        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,

        ALLOW_LIVE_TRADING=s.allow_live_trading,

        MAX_CONTENT_LENGTH=1048576,

        JWT_SECRET_KEY=s.jwt_secret_key,
        JWT_ACCESS_TOKEN_EXPIRES=timedelta(minutes=30),
        JWT_REFRESH_TOKEN_EXPIRES=timedelta(days=14),
        JWT_TOKEN_LOCATION=["headers"],

        # Retained for compatibility with existing agent routes.
        AGENT_SHARED_SECRET=s.agent_shared_secret,
    )

    origins = [
        origin.strip()
        for origin in (s.cors_origins or "").split(",")
        if origin.strip()
    ]

    CORS(
        app,
        resources={
            r"/api/*": {
                "origins": origins,
            }
        },
    )

    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)

    # Import all models before migrations and route operations.
    from . import models  # noqa: F401

    _register_jwt_callbacks(app)
    _register_blueprints(app)
    _register_health_endpoints(app)
    _register_web_routes(app)
    _register_error_handlers(app)

    _initialize_database(app, s)

    return app


# WSGI entry point used by the deployment server.
app = create_app()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5000")),
    )
