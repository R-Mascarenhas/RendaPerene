import datetime
import logging
import time

import streamlit as st

from core.constants import (
    ANNUAL_INTEREST_RATE,
    BAZIN_TARGET_SPREAD,
    BAZIN_TARGET_YIELD,
    BIRTH_DATE,
    CEILING_MODEL_SELECTION,
    DESIRED_INCOME_FIXED,
    DESIRED_INCOME_MW,
    DESIRED_INCOME_TYPE,
    INITIAL_EQUITY_AUTO,
    INITIAL_EQUITY_INPUT,
    INITIAL_EQUITY_MANUAL_OVERRIDE,
    MW_VALUE,
    PLANNING_START_DATE,
    RETIREMENT_AGE,
    SESSION_ACTIVE_DATABASE_GENERATION,
    SESSION_ANNUAL_INTEREST_RATE,
    SESSION_BAZIN_TARGET_SPREAD,
    SESSION_BAZIN_TARGET_YIELD,
    SESSION_BIRTH_DATE,
    SESSION_CALCULATED_EQUITY_CACHE,
    SESSION_CEILING_MODEL_SELECTION,
    SESSION_DESIRED_INCOME_FIXED,
    SESSION_DESIRED_INCOME_MW,
    SESSION_DESIRED_INCOME_TYPE,
    SESSION_INITIAL_EQUITY,
    SESSION_MW_VALUE,
    SESSION_PLANNING_START_DATE,
    SESSION_PLANNING_START_DATE_ENABLED,
    SESSION_PORTFOLIO_RESTORE_PREVIEW,
    SESSION_PORTFOLIO_RESTORE_PREVIEW_SOURCE,
    SESSION_REQUIRED_CONTRIBUTION_CACHE,
    SESSION_RETIREMENT_AGE,
    WIDGET_ACCUMULATION_PLAN_DRAFT_PREFIX,
    WIDGET_ACCUMULATION_PLAN_EDITOR_PREFIX,
    WIDGET_ACCUMULATION_PLAN_WEIGHTS_PREFIX,
    WIDGET_ASSET_ANNUAL_GOAL_PREFIX,
    WIDGET_B3_FILE_UPLOADER_PREFIX,
    WIDGET_BAZIN_SPREAD_INPUT,
    WIDGET_BAZIN_YIELD_INPUT,
    WIDGET_BIRTH_DATE,
    WIDGET_CEILING_MODEL_SELECTOR,
    WIDGET_INCOME_FIXED,
    WIDGET_INCOME_MW,
    WIDGET_INCOME_TYPE,
    WIDGET_INITIAL_EQUITY,
    WIDGET_INITIAL_EQUITY_DYNAMIC_PREFIX,
    WIDGET_INTEREST_RATE,
    WIDGET_MANUAL_ENTRY_PREFIX,
    WIDGET_MW_VALUE_PREFIX,
    WIDGET_PLANNING_START_DATE,
    WIDGET_PLANNING_START_DATE_ENABLED,
    WIDGET_PORTFOLIO_DELETE_CONFIRMATION_PREFIX,
    WIDGET_PORTFOLIO_DELETION_TARGET,
    WIDGET_PORTFOLIO_RESTORE_CONFIRMATION_PREFIX,
    WIDGET_PORTFOLIO_RESTORE_CREDENTIAL_KIND,
    WIDGET_PORTFOLIO_RESTORE_LOCAL_PACKAGE,
    WIDGET_PORTFOLIO_RESTORE_NEW_NAME_PREFIX,
    WIDGET_PORTFOLIO_RESTORE_PACKAGE,
    WIDGET_PORTFOLIO_RESTORE_PASSWORD,
    WIDGET_PORTFOLIO_RESTORE_RECOVERY_KEY,
    WIDGET_PORTFOLIO_RESTORE_SELECTION_PREFIX,
    WIDGET_PORTFOLIO_RESTORE_SOURCE,
    WIDGET_REINVESTMENT_GOAL_PREFIX,
    WIDGET_RETIREMENT_AGE,
    WIDGET_SHARE_QUANTITY_GOAL_PREFIX,
)
from core.strings import MODEL_CLASSIC
from views.cached_market_data import StreamlitCachedMarketData as MarketData
from views.cached_market_data import reset_market_data_observer

logger = logging.getLogger(__name__)
_lifecycle_logger = logging.getLogger(f"{__name__}.lifecycle")
_SESSION_POLL_SECONDS = 5
_SESSION_PAUSE_THRESHOLD_SECONDS = 15
_SESSION_RECONNECTION_GRACE_SECONDS = 120


class SessionManager:
    """Manages the initialization of the application's global session state."""

    @staticmethod
    def switch_portfolio(filename: str) -> bool:
        """Activate another portfolio and invalidate state loaded from the previous one."""
        if st.session_state.get("active_db") == filename:
            return False
        st.session_state["active_db"] = filename
        SessionManager.reset_portfolio_state()
        logger.info("portfolio.switched")
        return True

    @staticmethod
    def refresh_portfolio_generation(generation: str | None) -> bool:
        """Invalidate state when the database path now refers to another portfolio instance."""
        if SESSION_ACTIVE_DATABASE_GENERATION not in st.session_state:
            st.session_state[SESSION_ACTIVE_DATABASE_GENERATION] = generation
            return False
        if st.session_state[SESSION_ACTIVE_DATABASE_GENERATION] == generation:
            return False
        SessionManager.reset_portfolio_state()
        st.session_state[SESSION_ACTIVE_DATABASE_GENERATION] = generation
        return True

    @staticmethod
    def reset_portfolio_state():
        """Discard session values derived from the active portfolio database."""
        reset_market_data_observer()
        dividend_search = st.session_state.pop("dividend_search_session", None)
        if dividend_search is not None:
            dividend_search.invalidate()
        portfolio_keys = (
            "db_loaded",
            "processed_files",
            "b3_uploader_key",
            "b3_import_success_msg",
            "b3_import_preview",
            "b3_import_preview_serial",
            "pending_cost_ignore_request",
            "movement_edit_success",
            SESSION_BIRTH_DATE,
            SESSION_RETIREMENT_AGE,
            SESSION_DESIRED_INCOME_MW,
            SESSION_ANNUAL_INTEREST_RATE,
            SESSION_MW_VALUE,
            SESSION_INITIAL_EQUITY,
            INITIAL_EQUITY_MANUAL_OVERRIDE,
            SESSION_DESIRED_INCOME_TYPE,
            SESSION_DESIRED_INCOME_FIXED,
            SESSION_CEILING_MODEL_SELECTION,
            SESSION_BAZIN_TARGET_YIELD,
            SESSION_BAZIN_TARGET_SPREAD,
            SESSION_PLANNING_START_DATE,
            SESSION_PLANNING_START_DATE_ENABLED,
            SESSION_REQUIRED_CONTRIBUTION_CACHE,
            SESSION_CALCULATED_EQUITY_CACHE,
            WIDGET_BIRTH_DATE,
            WIDGET_RETIREMENT_AGE,
            WIDGET_INTEREST_RATE,
            WIDGET_INCOME_TYPE,
            WIDGET_INCOME_MW,
            WIDGET_INCOME_FIXED,
            WIDGET_CEILING_MODEL_SELECTOR,
            WIDGET_BAZIN_YIELD_INPUT,
            WIDGET_BAZIN_SPREAD_INPUT,
            WIDGET_PLANNING_START_DATE,
            WIDGET_PLANNING_START_DATE_ENABLED,
            WIDGET_INITIAL_EQUITY,
            WIDGET_PORTFOLIO_DELETION_TARGET,
            SESSION_PORTFOLIO_RESTORE_PREVIEW,
            SESSION_PORTFOLIO_RESTORE_PREVIEW_SOURCE,
            WIDGET_PORTFOLIO_RESTORE_PACKAGE,
            WIDGET_PORTFOLIO_RESTORE_SOURCE,
            WIDGET_PORTFOLIO_RESTORE_LOCAL_PACKAGE,
            WIDGET_PORTFOLIO_RESTORE_CREDENTIAL_KIND,
            WIDGET_PORTFOLIO_RESTORE_PASSWORD,
            WIDGET_PORTFOLIO_RESTORE_RECOVERY_KEY,
            SESSION_ACTIVE_DATABASE_GENERATION,
        )
        portfolio_prefixes = (
            "movement_editor_",
            "dividend_search_",
            "dividend_sync_v4_",
            "b3_match_",
            "b3_reconciliation_",
            WIDGET_MANUAL_ENTRY_PREFIX,
            WIDGET_ASSET_ANNUAL_GOAL_PREFIX,
            WIDGET_REINVESTMENT_GOAL_PREFIX,
            WIDGET_SHARE_QUANTITY_GOAL_PREFIX,
            WIDGET_ACCUMULATION_PLAN_DRAFT_PREFIX,
            WIDGET_ACCUMULATION_PLAN_EDITOR_PREFIX,
            WIDGET_ACCUMULATION_PLAN_WEIGHTS_PREFIX,
            WIDGET_B3_FILE_UPLOADER_PREFIX,
            WIDGET_MW_VALUE_PREFIX,
            WIDGET_INITIAL_EQUITY_DYNAMIC_PREFIX,
            WIDGET_PORTFOLIO_DELETE_CONFIRMATION_PREFIX,
            WIDGET_PORTFOLIO_RESTORE_SELECTION_PREFIX,
            WIDGET_PORTFOLIO_RESTORE_NEW_NAME_PREFIX,
            WIDGET_PORTFOLIO_RESTORE_CONFIRMATION_PREFIX,
        )
        for key in list(st.session_state):
            if key in portfolio_keys or (
                isinstance(key, str) and key.startswith(portfolio_prefixes)
            ):
                st.session_state.pop(key, None)

    @staticmethod
    def initialize():
        """Initializes shared parameters in the Session State on the first page load."""
        from services.planning_service import SimulationService

        # Load from Database on first run
        if "db_loaded" not in st.session_state:
            import sys

            if getattr(sys, "frozen", False):
                import threading

                threading.Thread(target=monitor_active_sessions, daemon=True).start()

            config = SimulationService.get_configuration()
            if config:
                try:
                    if isinstance(config[BIRTH_DATE], str):
                        st.session_state[SESSION_BIRTH_DATE] = datetime.datetime.strptime(
                            config[BIRTH_DATE], "%Y-%m-%d"
                        ).date()
                    else:
                        st.session_state[SESSION_BIRTH_DATE] = config[BIRTH_DATE]
                except Exception:
                    st.session_state[SESSION_BIRTH_DATE] = datetime.date(1992, 7, 9)

                st.session_state[SESSION_RETIREMENT_AGE] = config[RETIREMENT_AGE]
                st.session_state[SESSION_DESIRED_INCOME_MW] = float(config[DESIRED_INCOME_MW])
                st.session_state[SESSION_ANNUAL_INTEREST_RATE] = float(config[ANNUAL_INTEREST_RATE])
                st.session_state[SESSION_MW_VALUE] = float(config[MW_VALUE])
                st.session_state[SESSION_INITIAL_EQUITY] = float(config[INITIAL_EQUITY_INPUT])
                st.session_state[INITIAL_EQUITY_AUTO] = config.get(INITIAL_EQUITY_AUTO, False)
                st.session_state[INITIAL_EQUITY_MANUAL_OVERRIDE] = bool(
                    config.get(INITIAL_EQUITY_MANUAL_OVERRIDE, False)
                )
                st.session_state[SESSION_DESIRED_INCOME_TYPE] = config.get(
                    DESIRED_INCOME_TYPE, "MULTIPLIER"
                )
                st.session_state[SESSION_DESIRED_INCOME_FIXED] = float(
                    config.get(DESIRED_INCOME_FIXED, 10000.0)
                )

                # Load persistent Price-Ceiling model and variables
                st.session_state[SESSION_CEILING_MODEL_SELECTION] = config.get(
                    CEILING_MODEL_SELECTION, MODEL_CLASSIC
                )
                st.session_state[SESSION_BAZIN_TARGET_YIELD] = float(
                    config.get(BAZIN_TARGET_YIELD, 6.0)
                )
                st.session_state[SESSION_BAZIN_TARGET_SPREAD] = float(
                    config.get(BAZIN_TARGET_SPREAD, 3.0)
                )

                # Load persistent Planning Start Date configuration
                try:
                    start_date_val = config.get(PLANNING_START_DATE)
                    if start_date_val:
                        if isinstance(start_date_val, str):
                            st.session_state[SESSION_PLANNING_START_DATE] = (
                                datetime.datetime.strptime(start_date_val, "%Y-%m-%d").date()
                            )
                        else:
                            st.session_state[SESSION_PLANNING_START_DATE] = start_date_val
                        st.session_state[SESSION_PLANNING_START_DATE_ENABLED] = True
                    else:
                        st.session_state[SESSION_PLANNING_START_DATE] = datetime.date.today()
                        st.session_state[SESSION_PLANNING_START_DATE_ENABLED] = False
                except Exception:
                    st.session_state[SESSION_PLANNING_START_DATE] = datetime.date.today()
                    st.session_state[SESSION_PLANNING_START_DATE_ENABLED] = False
            st.session_state.db_loaded = True

        # Fallback Defaults (Using protected constants to prevent Streamlit widget unmount deletions!)
        if SESSION_BIRTH_DATE not in st.session_state:
            st.session_state[SESSION_BIRTH_DATE] = datetime.date(1992, 7, 9)
        if SESSION_RETIREMENT_AGE not in st.session_state:
            st.session_state[SESSION_RETIREMENT_AGE] = 65
        if SESSION_DESIRED_INCOME_MW not in st.session_state:
            st.session_state[SESSION_DESIRED_INCOME_MW] = 7.0
        if SESSION_ANNUAL_INTEREST_RATE not in st.session_state:
            st.session_state[SESSION_ANNUAL_INTEREST_RATE] = 6.0
        if SESSION_MW_VALUE not in st.session_state:
            st.session_state[SESSION_MW_VALUE] = MarketData.get_current_minimum_wage()
        if SESSION_INITIAL_EQUITY not in st.session_state:
            st.session_state[SESSION_INITIAL_EQUITY] = 0.0
        if INITIAL_EQUITY_AUTO not in st.session_state:
            st.session_state[INITIAL_EQUITY_AUTO] = False
        if INITIAL_EQUITY_MANUAL_OVERRIDE not in st.session_state:
            st.session_state[INITIAL_EQUITY_MANUAL_OVERRIDE] = False
        if SESSION_DESIRED_INCOME_TYPE not in st.session_state:
            st.session_state[SESSION_DESIRED_INCOME_TYPE] = "{INCOME_TYPE_MULTIPLIER}"
        if SESSION_DESIRED_INCOME_FIXED not in st.session_state:
            st.session_state[SESSION_DESIRED_INCOME_FIXED] = 10000.0

        # Fallback Model states
        if SESSION_CEILING_MODEL_SELECTION not in st.session_state:
            st.session_state[SESSION_CEILING_MODEL_SELECTION] = MODEL_CLASSIC
        if SESSION_BAZIN_TARGET_YIELD not in st.session_state:
            st.session_state[SESSION_BAZIN_TARGET_YIELD] = 6.0
        if SESSION_BAZIN_TARGET_SPREAD not in st.session_state:
            st.session_state[SESSION_BAZIN_TARGET_SPREAD] = 3.0

        # Fallback Planning Start Date states
        if SESSION_PLANNING_START_DATE not in st.session_state:
            st.session_state[SESSION_PLANNING_START_DATE] = datetime.date.today()
        if SESSION_PLANNING_START_DATE_ENABLED not in st.session_state:
            st.session_state[SESSION_PLANNING_START_DATE_ENABLED] = False

        # UI Caches
        if SESSION_REQUIRED_CONTRIBUTION_CACHE not in st.session_state:
            st.session_state[SESSION_REQUIRED_CONTRIBUTION_CACHE] = 0.0
        if SESSION_CALCULATED_EQUITY_CACHE not in st.session_state:
            st.session_state[SESSION_CALCULATED_EQUITY_CACHE] = 0.0


def monitor_active_sessions():
    """Stop packaged apps without connected tabs, allowing recovery after a long pause."""
    import os
    import sys

    from streamlit.runtime import get_instance

    logger.debug("session.monitor_started")

    # Grace period for the initial browser tab to load and connect
    time.sleep(15)

    has_had_session = False
    zero_session_count = 0
    previous_check = time.monotonic()
    previous_wall_check = time.time()
    reconnect_until = 0.0
    while True:
        time.sleep(_SESSION_POLL_SECONDS)
        now = time.monotonic()
        wall_now = time.time()
        elapsed = now - previous_check
        wall_elapsed = wall_now - previous_wall_check
        previous_check = now
        previous_wall_check = wall_now

        # Some platforms exclude suspended time from their monotonic clock.
        # Wall-clock jumps also grant grace rather than risk a premature exit;
        # only monotonic time controls expiration of the recovery deadline.
        if max(elapsed, wall_elapsed) > _SESSION_PAUSE_THRESHOLD_SECONDS or wall_elapsed < 0:
            zero_session_count = 0
            reconnect_until = now + _SESSION_RECONNECTION_GRACE_SECONDS
            _lifecycle_logger.info(
                "session.reconnection_grace_started grace_seconds=%s",
                _SESSION_RECONNECTION_GRACE_SECONDS,
            )

        runtime = get_instance()
        if runtime is None:
            zero_session_count = 0
            continue

        session_count = 0
        try:
            # list_active_sessions() returns ActiveSessionInfo (Streamlit 1.18.0+)
            sessions = runtime._session_mgr.list_active_sessions()
            session_count = len(sessions)
        except Exception as error:
            try:
                # list_sessions() is the older session info list (pre-1.18.0)
                sessions = runtime._session_mgr.list_sessions()
                session_count = len(sessions)
            except Exception as fallback_error:
                zero_session_count = 0
                logger.warning(
                    "session.monitor_failed primary_error_type=%s fallback_error_type=%s",
                    type(error).__name__,
                    type(fallback_error).__name__,
                )
                continue

        if session_count > 0:
            # An old socket may still appear active on the first resumed check.
            # Cancel grace only after observing a disconnect and reconnection.
            if reconnect_until and zero_session_count:
                reconnect_until = 0.0
                _lifecycle_logger.info("session.connection_restored")
            has_had_session = True
            zero_session_count = 0
        elif has_had_session:
            zero_session_count += 1

        # Keep the normal two-check shutdown delay outside the recovery window.
        if has_had_session and zero_session_count >= 2 and now >= reconnect_until:
            _lifecycle_logger.info("application.no_active_sessions")
            if "pytest" in sys.modules:
                runtime.stop()
                break
            else:
                import os

                os._exit(0)


def get_app_version() -> str:
    """Reads current application version from version.txt, supporting both dev and PyInstaller."""
    import os
    import sys

    try:
        # PyInstaller extracts resources to sys._MEIPASS at runtime
        base_path = sys._MEIPASS
    except AttributeError:
        base_path = os.path.abspath(".")

    version_path = os.path.join(base_path, "version.txt")
    if os.path.exists(version_path):
        try:
            with open(version_path, encoding="utf-8") as f:
                return f.read().strip()
        except Exception as error:
            logger.warning("application.version_unavailable error_type=%s", type(error).__name__)
    else:
        logger.warning("application.version_unavailable error_type=FileNotFoundError")
    return "0.0.0"
