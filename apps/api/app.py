
"""
Gold Scalper AI Flask application factory.

Central API control plane for:
- User authentication and licences
- Trading-account management
- Windows MT5 worker coordination
- Trading commands and account state
- Dashboard and administration

Architecture:
- Render hosts this Flask API.
- Customer MT5 accounts are intended to run through isolated
  Windows MT5 terminal sessions managed by enrolled workers.
- Workers communicate with the backend.
- Trading execution belongs to the worker-side execution system.
- The original entry strategy and its calculations must be preserved.

Important:
- This Flask application does not run MT5 terminals.
- This application does not execute trades.
- A functioning worker, MT5 adapter and trading engine
  must be implemented and connected separately.
- No Oracle bridge.
- No MetaApi.
- No Exness VPS dependency.
"""

import os
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, send_from_directory
from flask_cors import CORS
from sqlalchemy import text

from .config import Settings
from .extensions import db, migrate, jwt


# ============================================================
# DATABASE CONFIGURATION
# ============================================================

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


# ============================================================
# ENVIRONMENT HELPERS
# ============================================================

def _is_enabled(value):
    """Parse environment boolean values safely."""

    return str(value or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


# ============================================================
# BLUEPRINT REGISTRATION
# ============================================================

def _register_blueprints(app):
    """
    Register supported API blueprints.

    The old Exness VPS cloud-execution and EA-direct execution
    blueprints are intentionally not registered here.

    The agent blueprint remains the worker API integration point.
    Its endpoints must be updated to the Windows worker protocol
    before the new execution architecture is operational.
    """

    from .auth.routes import bp as auth_bp
    from .accounts.routes import bp as accounts_bp
    from .trading.commands.routes import bp as command_bp
    from .agent.routes import bp as worker_bp
    from .licences.routes import bp as licences_bp
    from .dashboard.routes import bp as dashboard_bp
    from .admin.routes import bp as admin_bp

    blueprints = (
        auth_bp,
        accounts_bp,
        command_bp,
        worker_bp,
        licences_bp,
        dashboard_bp,
        admin_bp,
    )

    for blueprint in blueprints:
        app.register_blueprint(blueprint)


# ============================================================
# JWT VALIDATION
# ============================================================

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


# ============================================================
# HEALTH AND READINESS ENDPOINTS
# ============================================================

def _execution_architecture():
    """
    Return descriptive architecture metadata.

    This does not claim that a Windows worker is connected
    or that MT5 execution is currently operational.
    """

    return {
        "backend": "RENDER",
        "execution_model": "WINDOWS_MT5_WORKER",
        "terminal": "METATRADER_5",
        "account_isolation": "PER_ACCOUNT",
        "strategy_location": "WORKER_EXECUTION_ENGINE",
        "oracle_bridge": False,
        "metaapi": False,
        "execution_ready": False,
        "note": (
            "Worker, MT5 adapter and trading engine integration "
            "must be completed and verified."
        ),
    }


def _register_health_endpoints(app):
    """Register liveness and readiness endpoints."""

    @app.get("/api/health/live")
    def live():
        return jsonify(
            status="alive",
            service="gold-scalper-api",
            backend="RENDER",
            execution_provider="WINDOWS_MT5_WORKER",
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
                execution_architecture=_execution_architecture(),
                live_trading_enabled=bool(
                    app.config.get("ALLOW_LIVE_TRADING", False)
                ),
            ), 200

        except Exception:
            app.logger.exception(
                "Database readiness check failed"
            )
            db.session.rollback()

            return jsonify(
                status="not_ready",
                service="gold-scalper-api",
                database_connected=False,
                execution_architecture=_execution_architecture(),
                live_trading_enabled=bool(
                    app.config.get("ALLOW_LIVE_TRADING", False)
                ),
            ), 503


# ============================================================
# WEB ROUTES
# ============================================================

def _register_web_routes(app):
    """Register the main web application route."""

    @app.get("/")
    def home():
        return send_from_directory(
            app.static_folder,
            "index.html",
        )


# ============================================================
# ERROR HANDLERS
# ============================================================

def _register_error_handlers(app):
    """Register consistent API error responses."""

    @app.errorhandler(404)
    def not_found(error):
        return jsonify(error="not_found"), 404

    @app.errorhandler(413)
    def request_too_large(error):
        return jsonify(error="request_too_large"), 413


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def _initialize_database(app, settings):
    """Initialize development tables and optionally bootstrap an admin."""

    with app.app_context():
        try:
            auto_create = _is_enabled(
                os.getenv("AUTO_CREATE_DB")
            )

            # Production schema changes should normally use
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


# ============================================================
# APPLICATION FACTORY
# ============================================================

def create_app(settings=None):
    """Create and configure the Flask application."""

    s = settings if settings is not None else Settings()

    if s.app_env == "production":
        from .config import validate_production_settings

        validate_production_settings(s)

    database_url = _normalize_database_url(
        s.database_url
    )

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

        # Retained for compatibility with the current agent routes.
        # Replace with worker-specific authentication when the
        # Windows worker protocol is implemented.
        AGENT_SHARED_SECRET=s.agent_shared_secret,
    )

    # ========================================================
    # CORS
    # ========================================================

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

    # ========================================================
    # EXTENSIONS
    # ========================================================

    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)

    # Import models before migrations and route operations.
    from . import models  # noqa: F401

    # ========================================================
    # APPLICATION REGISTRATION
    # ========================================================

    _register_jwt_callbacks(app)
    _register_blueprints(app)
    _register_health_endpoints(app)
    _register_web_routes(app)
    _register_error_handlers(app)

    # ========================================================
    # DATABASE INITIALIZATION
    # ========================================================

    _initialize_database(app, s)

    app.logger.info(
        "Gold Scalper API initialized: environment=%s",
        s.app_env,
    )

    app.logger.info(
        "Execution architecture configured: Windows MT5 worker"
    )

    return app


# ============================================================
# WSGI ENTRY POINT
# ============================================================

app = create_app()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5000")),
    )
