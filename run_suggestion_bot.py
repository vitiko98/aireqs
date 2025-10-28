#!/usr/bin/env python3
"""
Runner script for the Discord dialogue suggestion bot.

This script:
1. Loads configuration from a YAML file
2. Creates all necessary dependencies
3. Starts the Discord bot

Usage:
    python run_suggestion_bot.py [--config CONFIG_FILE]

Arguments:
    --config: Path to YAML configuration file (default: suggester.yaml)

Configuration file format: See config.example.yaml
"""

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dynaconf import Dynaconf

from aireqs.request_suggestions import (
    BotConfiguration,
    ReactionConfiguration,
    TimeoutConfiguration,
    create_discord_suggestion_bot,
    DiscordApprovalCallback,
    KinobotRequestApprovalCallback,
    DiscordSuggestionBot,
)
from aireqs.request_creator import (
    create_dialogue_request_service,
    LoggingAnnouncer,
    CreateDialogueRequest,
)
from aireqs.rest_client import KinobotAPIClientFactory
from aireqs.popular_movies import (
    TMDBContentProviderFactory,
    RadarrContentProviderFactory,
    MultiContentProvider,
)


# ============================================================================
# EXCEPTIONS
# ============================================================================


class ConfigurationError(Exception):
    """Raised when configuration is invalid or missing."""

    pass


class SetupError(Exception):
    """Raised when bot setup fails."""

    pass


# ============================================================================
# PROTOCOLS
# ============================================================================


class IConfigurationLoader(Protocol):
    """Interface for loading configuration."""

    def load(self, config_path: Path) -> Dynaconf:
        """Load configuration from file."""
        ...


class IConfigurationValidator(Protocol):
    """Interface for validating configuration."""

    def validate(self, settings: Dynaconf) -> None:
        """
        Validate configuration.

        Raises:
            ConfigurationError: If configuration is invalid
        """
        ...


class ILoggingConfigurator(Protocol):
    """Interface for configuring logging."""

    def configure(self, settings: Dynaconf) -> None:
        """Configure logging base on settings."""
        ...


class IBotFactory(Protocol):
    """Interface for creating bot instances."""

    def create(self, settings: Dynaconf) -> DiscordSuggestionBot:
        """
        Create a fully configured bot instance.

        Raises:
            SetupError: If bot creation fails
        """
        ...


# ============================================================================
# CONFIGURATION LOADING
# ============================================================================


class DynaconfConfigurationLoader:
    """Loads configuration using Dynaconf."""

    def load(self, config_path: Path) -> Dynaconf:
        """
        Load configuration from YAML file.

        Args:
            config_path: Path to configuration file

        Returns:
            Dynaconf settings object

        Raises:
            ConfigurationError: If file doesn't exist or can't be loaded
        """
        if not config_path.exists():
            raise ConfigurationError(
                f"Configuration file not found: {config_path}\n"
                f"Please create a configuration file or specify a different path with --config"
            )

        try:
            return Dynaconf(
                settings_files=[str(config_path)],
                environments=False,
            )
        except Exception as e:
            raise ConfigurationError(
                f"Error loading configuration from {config_path}: {e}"
            ) from e


# ============================================================================
# CONFIGURATION VALIDATION
# ============================================================================


@dataclass
class RequiredField:
    """Represents a required configuration field."""

    path: str
    description: str


class ConfigurationValidator:
    """Validates that required configuration fields are present."""

    def __init__(self):
        self._required_fields = [
            RequiredField("discord.bot_token", "Discord bot token"),
            RequiredField("discord.channel_id", "Discord channel ID"),
            RequiredField("discord.user_id", "Discord user ID for Kinobot requests"),
            RequiredField("api.deepseek_api_key", "DeepSeek API key"),
            RequiredField("api.kinobot_base_url", "Kinobot base URL"),
            RequiredField("api.kinobot_api_key", "Kinobot API key"),
            RequiredField("paths.cache_dir", "Cache directory path"),
            RequiredField("paths.tracker_file", "Tracker file path"),
        ]

    def validate(self, settings: Dynaconf)-> None:
        """
        Validate that all required configuration values are present.

        Args:
            settings: Dynaconf settings object

        Raises:
            ConfigurationError: If required configuration is missing
        """
        missing = []

        for field in self._required_fields:
            try:
                value = settings.get(field.path)
                if value is None or (isinstance(value, str) and not value.strip()):
                    missing.append(f"{field.description} ({field.path})")
            except Exception:
                missing.append(f"{field.description} ({field.path})")

        if missing:
            raise ConfigurationError(
                "Missing required configuration fields:\n"
                + "\n".join(f"  - {field}" for field in missing)
            )


# ============================================================================
# LOGGING CONFIGURATION
# ============================================================================


class LoggingConfigurator:
    """Configures application logging."""

    def configure(self, settings: Dynaconf) -> None:
        """
        Configure logging based on settings.

        Args:
            settings: Dynaconf settings object
        """
        level = settings.get("logging.level", "INFO")
        log_to_file = settings.get("logging.log_to_file", False)
        log_file_path = settings.get("paths.log_file")

        handlers = [logging.StreamHandler(sys.stdout)]

        if log_to_file:
            log_path = (
                Path(log_file_path) if log_file_path else Path("suggestion_bot.log")
            )
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(logging.FileHandler(log_path))

        logging.basicConfig(
            level=getattr(logging, level.upper(), logging.INFO),
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            handlers=handlers,
        )


# ============================================================================
# BOT FACTORY
# ============================================================================


class DiscordBotFactory:
    """Factory for creating Discord bot instances with all dependencies."""

    def __init__(
        self,
        config_validator: IConfigurationValidator,
        logging_configurator: ILoggingConfigurator,
    ):
        self._config_validator = config_validator
        self._logging_configurator = logging_configurator
        self._logger = logging.getLogger(__name__)

    def create(self, settings: Dynaconf) -> DiscordSuggestionBot:
        """
        Create a fully configured bot instance.

        Args:
            settings: Dynaconf settings object

        Returns:
            Configured DiscordSuggestionBot instance

        Raises:
            SetupError: If bot creation fails
        """
        try:
            # Validate configuration
            self._logger.info("Validating configuration...")
            self._config_validator.validate(settings)
            self._logger.info("✓ Configuration validated successfully")

            # Log configuration summary
            self._log_configuration_summary(settings)

            # Setup directories
            self._logger.info("Setting up directories...")
            cache_dir, tracker_file = self._setup_directories(settings)
            self._logger.info(f"✓ Cache directory ready: {cache_dir.absolute()}")
            self._logger.info(
                f"✓ Tracker directory ready: {tracker_file.parent.absolute()}"
            )

            # Create dependencies
            self._logger.info("")
            self._logger.info("Initializing dialogue request service...")
            dialogue_creator = self._create_dialogue_service(settings, cache_dir)
            self._logger.info("✓ Dialogue request service initialized")

            self._logger.info("Initializing Kinobot API client...")
            api_client = self._create_api_client(settings)
            self._logger.info("✓ Kinobot API client initialized")

            # Create bot configuration
            self._logger.info("Creating bot configuration...")
            bot_config = self._create_bot_configuration(settings)
            self._logger.info("✓ Bot configuration created")

            # Create bot WITHOUT approval callback first
            # We'll set it after the bot is created and we have access to the channel
            self._logger.info("Creating Discord bot instance...")
            bot = create_discord_suggestion_bot(
                config=bot_config,
                dialogue_creator=dialogue_creator,
                api_client=api_client,
                tracker_file=tracker_file,
                approval_callback=None,  # Will be set after bot connects
            )
            self._logger.info("✓ Discord bot instance created")

            # Store a reference to set the callback later
            bot._pending_approval_callback_setup = True
            bot._api_client = api_client  # Store for callback setup
            bot._bot_config = bot_config  # Store for callback setup

            return bot

        except ConfigurationError:
            raise
        except Exception as e:
            raise SetupError(f"Failed to create bot: {e}") from e

    def _log_configuration_summary(self, settings: Dynaconf) -> None:
        """Log a summary of the configuration."""
        self._logger.info("")
        self._logger.info("Configuration Summary:")
        self._logger.info("-" * 80)
        self._logger.info(f"Discord channel ID: {settings.discord.channel_id}")
        self._logger.info(f"Discord user ID: {settings.discord.user_id}")
        self._logger.info(
            f"Discord username: {settings.discord.get('username', 'mr kino')}"
        )
        self._logger.info(
            f"Approval threshold: {settings.reactions.approval_threshold} "
            f"{settings.reactions.positive_emoji} reactions"
        )

        # Log instant approval configuration
        instant_approval_users = settings.reactions.get("instant_approval_user_ids", [])
        instant_approval_roles = settings.reactions.get("instant_approval_role_ids", [])
        
        if instant_approval_users or instant_approval_roles:
            parts = []
            if instant_approval_users:
                parts.append(f"{len(instant_approval_users)} privileged user(s)")
            if instant_approval_roles:
                parts.append(f"{len(instant_approval_roles)} privileged role(s)")
            
            self._logger.info(
                f"Instant approval: {' and '.join(parts)} "
                f"can approve with {settings.reactions.get('instant_approval_emoji', '✅')}"
            )
        else:
            self._logger.info("Instant approval: disabled")

        self._logger.info(
            f"Suggestion timeout: {settings.timeouts.suggestion_timeout_hours} hours"
        )
        self._logger.info(
            f"Check interval: {settings.timeouts.check_interval_minutes} minutes"
        )
        self._logger.info(
            f"Cleanup interval: {settings.timeouts.cleanup_interval_minutes} minutes"
        )
        self._logger.info(f"Cache directory: {settings.paths.cache_dir}")
        self._logger.info(f"Tracker file: {settings.paths.tracker_file}")
        self._logger.info(f"Max subtitle lines: {settings.dialogue.max_subtitle_lines}")
        self._logger.info(
            f"Selections per movie: {settings.dialogue.selections_per_movie}"
        )
        self._logger.info("-" * 80)
        self._logger.info("")

    def _setup_directories(self, settings: Dynaconf) -> tuple[Path, Path]:
        """
        Create necessary directories.

        Returns:
            Tuple of (cache_dir, tracker_file)
        """
        cache_dir = Path(settings.paths.cache_dir)
        tracker_file = Path(settings.paths.tracker_file)

        cache_dir.mkdir(parents=True, exist_ok=True)
        tracker_file.parent.mkdir(parents=True, exist_ok=True)

        return cache_dir, tracker_file

    def _create_dialogue_service(
        self, settings: Dynaconf, cache_dir: Path
    ) -> CreateDialogueRequest:
        """Create dialogue request service with all enabled content providers."""
        announcer = LoggingAnnouncer()

        # Collect all enabled provider factories
        factories = []

        # TMDB provider
        if settings.get("content.tmdb.enabled", True):
            factories.append(TMDBContentProviderFactory())
            self._logger.info("✓ TMDB provider enabled")

        # Radarr provider
        if settings.get("content.radarr.enabled", False):
            year_range = (
                settings.get("content.radarr.year_range_start", 2000),
                settings.get("content.radarr.year_range_end", 2024),
            )
            factories.append(
                RadarrContentProviderFactory(
                    base_url=settings.content.radarr.base_url, year_range=year_range
                )
            )
            self._logger.info(
                f"✓ Radarr provider enabled (year range: {year_range[0]}-{year_range[1]})"
            )

        if not factories:
            raise ValueError("At least one content provider must be enabled")

        # Create providers from factories
        providers = []

        for factory in factories:
            factory_name = factory.__class__.__name__.replace(
                "ContentProviderFactory", ""
            )

            # Get API key based on factory type
            if "TMDB" in factory_name:
                api_key = settings.api.tmdb_api_key
            elif "Radarr" in factory_name:
                api_key = settings.content.radarr.api_key
            else:
                self._logger.warning(f"Unknown factory type: {factory_name}, skipping")
                continue

            provider = factory.create(api_key)
            providers.append(provider)

        # Create a multi-provider wrapper
        multi_provider = MultiContentProvider(providers)

        # Create a factory that returns our multi-provider
        class MultiProviderFactory:
            def __init__(self, provider):
                self._provider = provider

            def create(self, api_key):
                return self._provider

        factory = MultiProviderFactory(multi_provider)

        return create_dialogue_request_service(
            deepseek_api_key=settings.api.deepseek_api_key,
            kinobot_base_url=settings.api.kinobot_base_url,
            kinobot_api_key=settings.api.kinobot_api_key,
            content_provider_factory=factory,
            content_api_key="",  # Not used by MultiProviderFactory
            announcer=announcer,
            cache_dir=cache_dir,
            max_subtitle_lines=settings.dialogue.max_subtitle_lines,
            chunk_size=settings.dialogue.chunk_size,
            selections_per_movie=settings.dialogue.selections_per_movie,
        )

    def _create_api_client(self, settings: Dynaconf):
        """Create Kinobot API client."""
        return KinobotAPIClientFactory.create(
            base_url=settings.api.kinobot_base_url,
            api_key=settings.api.kinobot_api_key,
        )

    def _create_bot_configuration(self, settings: Dynaconf) -> BotConfiguration:
        """Create bot configuration from settings."""
        return BotConfiguration(
            discord_token=settings.discord.bot_token,
            channel_id=settings.discord.channel_id,
            user_id=settings.discord.user_id,
            username=settings.discord.get("username", "mr kino"),
            reactions=ReactionConfiguration(
                positive_emoji=settings.reactions.positive_emoji,
                negative_emoji=settings.reactions.negative_emoji,
                approval_threshold=settings.reactions.approval_threshold,
                instant_approval_user_ids=settings.reactions.get(
                    "instant_approval_user_ids", []
                ),
                instant_approval_role_ids=settings.reactions.get(
                    "instant_approval_role_ids", []
                ),
                instant_approval_emoji=settings.reactions.get(
                    "instant_approval_emoji", "✅"
                ),
            ),
            timeouts=TimeoutConfiguration(
                suggestion_timeout_hours=settings.timeouts.suggestion_timeout_hours,
                check_interval_minutes=settings.timeouts.check_interval_minutes,
                cleanup_interval_minutes=settings.timeouts.cleanup_interval_minutes,
                message_delay_seconds=settings.timeouts.message_delay_seconds,
            ),
        )


# ============================================================================
# APPLICATION RUNNER
# ============================================================================


class BotRunner:
    """Orchestrates bot startup and execution."""

    def __init__(
        self,
        config_loader: IConfigurationLoader,
        logging_configurator: ILoggingConfigurator,
        bot_factory: IBotFactory,
    ):
        self._config_loader = config_loader
        self._logging_configurator = logging_configurator
        self._bot_factory = bot_factory
        self._logger: logging.Logger | None = None

    def run(self, config_path: Path) -> None:
        """
        Run the bot.

        Args:
            config_path: Path to configuration file

        Raises:
            ConfigurationError: If configuration is invalid
            SetupError: If bot setup fails
        """
        # Load configuration first (before logging is configured)
        settings = self._config_loader.load(config_path)

        # Configure logging
        self._logging_configurator.configure(settings)
        self._logger = logging.getLogger(__name__)

        # Log startup
        self._logger.info("=" * 80)
        self._logger.info("Discord Dialogue Suggestion Bot")
        self._logger.info("=" * 80)
        self._logger.info(f"Configuration file: {config_path.absolute()}")

        # Create bot
        bot = self._bot_factory.create(settings)

        # Setup approval callback after bot is created
        # We need to do this in on_ready when we have access to the channel
        original_on_ready = bot.on_ready

        async def on_ready_with_callback():
            await original_on_ready()

            # Now that we're connected and have the channel, set up the Kinobot callback
            if hasattr(bot, "_pending_approval_callback_setup") and bot._channel:
                self._logger.info("Setting up Kinobot request approval callback...")
                approval_callback = KinobotRequestApprovalCallback(
                    api_client=bot._api_client,
                    channel=bot._channel,  # Pass the channel so images can be posted
                    user_id=bot._bot_config.user_id,
                    username=bot._bot_config.username,
                )
                bot._use_case._approval_callback = approval_callback
                self._logger.info("✓ Kinobot request approval callback configured")
                delattr(bot, "_pending_approval_callback_setup")

        bot.on_ready = on_ready_with_callback

        # Run bot
        self._logger.info("")
        self._logger.info("=" * 80)
        self._logger.info("Starting Discord bot...")
        self._logger.info("Press Ctrl+C to stop")
        self._logger.info("=" * 80)
        self._logger.info("")

        bot.run(settings.discord.bot_token)


# ============================================================================
# COMMAND LINE INTERFACE
# ============================================================================


def parse_arguments() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Discord dialogue suggestion bot",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=Path("suggester.yaml"),
        help="Path to YAML configuration file (default: suggester.yaml)",
    )

    return parser.parse_args()


def main():
    """Main entry point for the bot."""
    args = parse_arguments()

    # Create dependencies
    config_loader = DynaconfConfigurationLoader()
    config_validator = ConfigurationValidator()
    logging_configurator = LoggingConfigurator()
    bot_factory = DiscordBotFactory(
        config_validator=config_validator,
        logging_configurator=logging_configurator,
    )

    # Create runner
    runner = BotRunner(
        config_loader=config_loader,
        logging_configurator=logging_configurator,
        bot_factory=bot_factory,
    )

    try:
        runner.run(args.config)
    except KeyboardInterrupt:
        logger = logging.getLogger(__name__)
        logger.info("")
        logger.info("=" * 80)
        logger.info("Bot stopped by user (Ctrl+C)")
        logger.info("=" * 80)
        sys.exit(0)
    except ConfigurationError as e:
        # Configuration errors are user-facing, so don't show stack trace
        print(f"Configuration error: {e}", file=sys.stderr)
        sys.exit(1)
    except SetupError as e:
        # Setup errors might need debugging, so show stack trace
        logger = logging.getLogger(__name__)
        logger.error("=" * 80)
        logger.error("SETUP ERROR")
        logger.error("=" * 80)
        logger.error(f"Error: {e}", exc_info=True)
        logger.error("=" * 80)
        sys.exit(1)
    except Exception as e:
        # Unexpected errors definitely need debugging
        logger = logging.getLogger(__name__)
        logger.error("=" * 80)
        logger.error("FATAL ERROR")
        logger.error("=" * 80)
        logger.error(f"Error: {e}", exc_info=True)
        logger.error("=" * 80)
        sys.exit(1)


if __name__ == "__main__":
    main()
