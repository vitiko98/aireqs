"""
Discord bot for sending dialogue suggestions and processing user reactions.

Architecture:
- Domain models: SuggestionMessage, BotConfiguration
- Protocols: IRequestExecutor, ISuggestionTracker, IApprovalCallback
- Use case: SendDialogueSuggestions
- Infrastructure: DiscordSuggestionBot, JSONSuggestionTracker
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol, Literal
import json

import discord
from discord.ext import tasks
from pydantic import BaseModel, Field

from .request_creator import DialogueRequestModel, CreateDialogueRequest

logger = logging.getLogger(__name__)


# ============================================================================
# CONFIGURATION
# ============================================================================


class ReactionConfiguration(BaseModel):
    """Configuration for reaction thresholds and emojis."""

    positive_emoji: str = Field(
        default="👍", description="Emoji for positive reactions"
    )
    negative_emoji: str = Field(
        default="❌", description="Emoji for negative reactions"
    )
    approval_threshold: int = Field(
        default=3,
        ge=1,
        description="Number of positive reactions needed for approval",
    )
    instant_approval_user_ids: list[str] = Field(
        default_factory=list,
        description="List of user IDs that can instantly approve with positive emoji",
    )
    instant_approval_role_ids: list[str] = Field(
        default_factory=list,
        description="List of role IDs whose members can instantly approve with positive emoji",
    )
    instant_approval_emoji: str = Field(
        default="✅",
        description="Emoji for instant approval (defaults to ✅, but typically same as positive_emoji)",
    )


class TimeoutConfiguration(BaseModel):
    """Configuration for timeouts and intervals."""

    suggestion_timeout_hours: int = Field(
        default=3, ge=1, description="Hours before a suggestion expires"
    )
    check_interval_minutes: int = Field(
        default=60, ge=1, description="Minutes between checking for new suggestions"
    )
    cleanup_interval_minutes: int = Field(
        default=30, ge=1, description="Minutes between cleanup runs"
    )
    message_delay_seconds: int = Field(
        default=2, ge=0, description="Delay between sending messages"
    )


class BotConfiguration(BaseModel):
    """Complete configuration for the Discord suggestion bot."""

    discord_token: str = Field(description="Discord bot token")
    channel_id: int = Field(description="Discord channel ID for posting suggestions")
    user_id: str = Field(description="User ID for creating Kinobot requests")
    username: str = Field(
        default="mr kino", description="Username for creating Kinobot requests"
    )
    reactions: ReactionConfiguration = Field(default_factory=ReactionConfiguration)
    timeouts: TimeoutConfiguration = Field(default_factory=TimeoutConfiguration)

    class Config:
        frozen = True  # Make configuration immutable


# ============================================================================
# DOMAIN MODELS
# ============================================================================


ApprovalType = Literal["threshold", "instant_user", "instant_role"]


@dataclass
class ApprovalContext:
    """Context information about how a suggestion was approved."""

    approval_type: ApprovalType
    thumbs_up_count: int
    thumbs_down_count: int
    user_id: str | None = None
    user_roles: list[str] | None = None


@dataclass
class SuggestionMessage:
    """Represents a sent suggestion message."""

    message_id: int
    movie_id: str
    movie_title: str
    dialogue_request: DialogueRequestModel | None
    command: str
    sent_at: datetime
    expires_at: datetime
    thumbs_up_count: int = 0
    thumbs_down_count: int = 0
    executed: bool = False


@dataclass
class ReactionThreshold:
    """Configuration for reaction thresholds."""

    positive_emoji: str = "👍"
    negative_emoji: str = "❌"
    approval_threshold: int = 3
    timeout_hours: int = 3


# ============================================================================
# PROTOCOLS (INTERFACES)
# ============================================================================


class IRequestExecutor(Protocol):
    """Interface for executing Kinobot requests."""

    async def execute_request(self, command: str) -> list[str]:
        """
        Execute a request command and return image URLs.

        Args:
            command: Request command string (e.g., "Movie [1] [2] [3]")

        Returns:
            List of image URLs
        """
        ...


class ISuggestionTracker(Protocol):
    """Interface for tracking sent suggestions."""

    def is_suggestion_sent(self, movie_id: str, dialogue_hash: str) -> bool:
        """Check if a suggestion was already sent."""
        ...

    def mark_suggestion_sent(
        self,
        movie_id: str,
        dialogue_hash: str,
        message_id: int,
        movie_title: str,
        command: str,
    ) -> None:
        """Mark a suggestion as sent."""
        ...

    def get_active_suggestions(self) -> list[SuggestionMessage]:
        """Get all active (non-expired) suggestions."""
        ...

    def update_suggestion(
        self, message_id: int, thumbs_up: int, thumbs_down: int, executed: bool
    ) -> None:
        """Update suggestion reaction counts and execution status."""
        ...

    def remove_expired_suggestions(self, current_time: datetime) -> list[int]:
        """Remove expired suggestions and return their message IDs."""
        ...


class IApprovalCallback(Protocol):
    """Interface for handling approved suggestions."""

    async def on_suggestion_approved(
        self, suggestion: SuggestionMessage, image_urls: list[str], context: ApprovalContext
    ) -> None:
        """
        Called when a suggestion reaches approval threshold.

        Args:
            suggestion: The approved suggestion
            image_urls: Generated image URLs from the request
            context: Context about how the approval happened
        """
        ...


# ============================================================================
# USE CASE
# ============================================================================


class SendDialogueSuggestions:
    """
    Use case for sending dialogue suggestions to Discord.

    Follows SRP: Only orchestrates suggestion sending and reaction tracking.
    Follows DIP: Depends on abstractions for request creation, execution, tracking, and callbacks.

    Supports both streaming and batch modes for getting suggestions.
    """

    def __init__(
        self,
        dialogue_creator: CreateDialogueRequest,
        request_executor: IRequestExecutor,
        suggestion_tracker: ISuggestionTracker,
        approval_callback: IApprovalCallback,
        reaction_config: ReactionConfiguration,
        timeout_hours: int = 3,
    ):
        self._dialogue_creator = dialogue_creator
        self._request_executor = request_executor
        self._tracker = suggestion_tracker
        self._approval_callback = approval_callback
        self._reaction_config = reaction_config
        self._timeout_hours = timeout_hours

    def get_new_suggestions(self) -> list[tuple[DialogueRequestModel, str]]:
        """
        Get new dialogue suggestions that haven't been sent yet (batch mode).

        Returns:
            List of tuples (DialogueRequestModel, command_string)
        """
        logger.info("Generating dialogue suggestions (batch mode)...")

        suggestions = []
        for request, command in self.get_new_suggestions_streaming():
            suggestions.append((request, command))

        logger.info(f"Generated {len(suggestions)} new suggestions")
        return suggestions

    async def get_new_suggestions_streaming_async(self):
        """
        Get new dialogue suggestions asynchronously, yielding them as they become available.

        This runs the synchronous streaming in an executor to avoid blocking the event loop.

        Yields:
            Tuple of (DialogueRequestModel, command_string)
        """
        logger.info("Generating dialogue suggestions (async streaming)...")

        # Run the synchronous generator in an executor
        loop = asyncio.get_event_loop()

        # We need to consume the generator in chunks to avoid blocking
        def get_next_batch(generator, batch_size=1):
            """Get next batch of items from generator."""
            batch = []
            try:
                for _ in range(batch_size):
                    batch.append(next(generator))
            except StopIteration:
                pass
            return batch

        # Create the generator
        generator = self.get_new_suggestions_streaming()

        while True:
            # Get next batch in executor to avoid blocking
            batch = await loop.run_in_executor(None, get_next_batch, generator, 1)

            if not batch:
                break

            for item in batch:
                yield item

    def get_new_suggestions_streaming(self):
        """
        Get new dialogue suggestions that haven't been sent yet, yielding them as they become available.

        Yields:
            Tuple of (DialogueRequestModel, command_string)
        """
        logger.info("Generating dialogue suggestions (streaming)...")

        for request in self._dialogue_creator.execute_streaming():
            # Create command string
            command = self._build_command(request)

            # Create hash for deduplication
            dialogue_hash = self._hash_dialogue(request)

            # Check if already sent
            if not self._tracker.is_suggestion_sent(
                request.selection.movie_id, dialogue_hash
            ):
                logger.debug(
                    f"New suggestion: {request.selection.movie_title} - {command}"
                )
                yield (request, command)
            else:
                logger.debug(f"Skipping already sent: {request.selection.movie_title}")

    def _build_command(self, request: DialogueRequestModel) -> str:
        """
        Build command string from dialogue request.

        Args:
            request: Dialogue request model

        Returns:
            Command string like "Movie [1] [2] [3]"
        """
        indices = [str(sub.index) for sub in request.selection.subtitle_lines]
        return f"{request.selection.movie_title} [{'] ['.join(indices)}]"

    def _hash_dialogue(self, request: DialogueRequestModel) -> str:
        """
        Create a hash for dialogue deduplication.

        Args:
            request: Dialogue request model

        Returns:
            Hash string
        """
        indices = [str(sub.index) for sub in request.selection.subtitle_lines]
        return f"{request.selection.movie_id}:{'_'.join(indices)}"

    async def process_reaction(
        self, message_id: int, emoji: str, is_add: bool, user_id: str | None = None, user_roles: list[str] | None = None
    ) -> SuggestionMessage | None:
        """
        Process a reaction on a suggestion message.

        Args:
            message_id: Discord message ID
            emoji: Emoji that was reacted
            is_add: True if reaction added, False if removed
            user_id: ID of user who reacted (optional, for instant approval)
            user_roles: List of role IDs the user has (optional, for instant approval)

        Returns:
            Updated SuggestionMessage if it should be executed, None otherwise
        """
        suggestions = self._tracker.get_active_suggestions()
        suggestion = next((s for s in suggestions if s.message_id == message_id), None)

        if not suggestion:
            logger.debug(f"No active suggestion found for message {message_id}")
            return None

        if suggestion.executed:
            logger.debug(f"Suggestion {message_id} already executed, ignoring reaction")
            return None

        # Log reaction details
        logger.info(
            f"Processing reaction: emoji={emoji}, is_add={is_add}, user_id={user_id}, roles={user_roles}"
        )

        # Check for instant approval - privileged user OR privileged role must use positive emoji
        has_privileged_user = user_id and user_id in self._reaction_config.instant_approval_user_ids
        has_privileged_role = user_roles and any(
            role_id in self._reaction_config.instant_approval_role_ids 
            for role_id in user_roles
        )
        
        if (
            is_add
            and (has_privileged_user or has_privileged_role)
            and emoji == self._reaction_config.positive_emoji
        ):
            approval_reason = "privileged user" if has_privileged_user else "privileged role"
            logger.info(
                f"⚡ INSTANT APPROVAL by {approval_reason} (user: {user_id}, roles: {user_roles}) for message {message_id}"
            )

            try:
                # Execute request
                logger.info(f"Executing: {suggestion.command}")
                image_urls = await self._request_executor.execute_request(
                    suggestion.command
                )
                logger.info(f"✓ Got {len(image_urls)} images")

                # Mark as executed
                suggestion.executed = True
                self._tracker.update_suggestion(
                    message_id,
                    suggestion.thumbs_up_count,
                    suggestion.thumbs_down_count,
                    True,
                )

                # Create approval context
                context = ApprovalContext(
                    approval_type="instant_user" if has_privileged_user else "instant_role",
                    thumbs_up_count=suggestion.thumbs_up_count,
                    thumbs_down_count=suggestion.thumbs_down_count,
                    user_id=user_id,
                    user_roles=user_roles,
                )

                # Call callback
                logger.info(f"Calling approval callback...")
                await self._approval_callback.on_suggestion_approved(
                    suggestion, image_urls, context
                )
                logger.info(
                    f"✅ Instant approval completed for {suggestion.movie_title}"
                )

                return suggestion

            except Exception as e:
                logger.error(f"❌ Instant approval failed: {e}", exc_info=True)
                return None

        # Update counts for regular reactions
        delta = 1 if is_add else -1

        if emoji == self._reaction_config.positive_emoji:
            suggestion.thumbs_up_count += delta
            logger.debug(
                f"{'Added' if is_add else 'Removed'} positive reaction on message {message_id} "
                f"(now {suggestion.thumbs_up_count}/{self._reaction_config.approval_threshold})"
            )
        elif emoji == self._reaction_config.negative_emoji:
            suggestion.thumbs_down_count += delta
            logger.debug(
                f"{'Added' if is_add else 'Removed'} negative reaction on message {message_id} "
                f"(now {suggestion.thumbs_down_count})"
            )
        else:
            logger.debug(f"Ignoring untracked emoji {emoji} on message {message_id}")
            return None

        # Ensure counts don't go negative
        suggestion.thumbs_up_count = max(0, suggestion.thumbs_up_count)
        suggestion.thumbs_down_count = max(0, suggestion.thumbs_down_count)

        # Update tracker
        self._tracker.update_suggestion(
            message_id,
            suggestion.thumbs_up_count,
            suggestion.thumbs_down_count,
            suggestion.executed,
        )

        logger.debug(
            f"Reaction counts updated for message {message_id}: "
            f"{self._reaction_config.positive_emoji} {suggestion.thumbs_up_count} "
            f"{self._reaction_config.negative_emoji} {suggestion.thumbs_down_count}"
        )

        # Check if positive threshold reached (only positive reactions approve)
        if suggestion.thumbs_up_count >= self._reaction_config.approval_threshold:
            logger.info(
                f"🎉 Suggestion {message_id} reached approval threshold "
                f"(👍 {suggestion.thumbs_up_count} >= {self._reaction_config.approval_threshold})"
            )

            # Execute request
            try:
                image_urls = await self._request_executor.execute_request(
                    suggestion.command
                )

                # Mark as executed
                suggestion.executed = True
                self._tracker.update_suggestion(
                    message_id,
                    suggestion.thumbs_up_count,
                    suggestion.thumbs_down_count,
                    True,
                )

                # Create approval context
                context = ApprovalContext(
                    approval_type="threshold",
                    thumbs_up_count=suggestion.thumbs_up_count,
                    thumbs_down_count=suggestion.thumbs_down_count,
                    user_id=user_id,
                    user_roles=user_roles,
                )

                # Call approval callback
                await self._approval_callback.on_suggestion_approved(
                    suggestion, image_urls, context
                )

                logger.info(f"✅ Suggestion {message_id} executed successfully")
                return suggestion
            except Exception as e:
                logger.error(
                    f"Failed to execute suggestion {message_id}: {e}", exc_info=True
                )
                return None

        return None

    def cleanup_expired(self) -> list[int]:
        """
        Remove expired suggestions.

        Returns:
            List of expired message IDs that should be deleted
        """
        current_time = datetime.now()
        expired_ids = self._tracker.remove_expired_suggestions(current_time)

        if expired_ids:
            logger.info(f"Cleaned up {len(expired_ids)} expired suggestions")

        return expired_ids


# ============================================================================
# INFRASTRUCTURE - DISCORD BOT
# ============================================================================


class DiscordSuggestionBot(discord.Client):
    """
    Discord bot for sending and managing dialogue suggestions.

    Follows SRP: Only responsible for Discord integration.
    Follows OCP: Behavior extended via injected use case and callbacks.

    Sends suggestions as they become available using streaming.
    After getting each selection, fetches quotes and displays in console before sending.
    """

    def __init__(
        self,
        use_case: SendDialogueSuggestions,
        config: BotConfiguration,
        *args,
        **kwargs,
    ):
        # Enable reactions intent to receive reaction events
        intents = discord.Intents.default()
        intents.reactions = True

        super().__init__(intents=intents, *args, **kwargs)

        self._use_case = use_case
        self._config = config
        self._channel: discord.TextChannel | None = None

    async def on_ready(self):
        """Called when bot is ready."""
        logger.info(f"Bot logged in as {self.user}")

        # Get channel
        self._channel = self.get_channel(self._config.channel_id)
        if not self._channel:
            logger.error(f"Channel {self._config.channel_id} not found")
            return

        logger.info(f"Using channel: {self._channel.name}")

        # Start background tasks with configured intervals
        if not self.check_suggestions.is_running():
            self.check_suggestions.change_interval(
                minutes=self._config.timeouts.check_interval_minutes
            )
            self.check_suggestions.start()
            logger.info(
                f"Started suggestion check loop (every {self._config.timeouts.check_interval_minutes} minutes)"
            )

        if not self.cleanup_expired.is_running():
            self.cleanup_expired.change_interval(
                minutes=self._config.timeouts.cleanup_interval_minutes
            )
            self.cleanup_expired.start()
            logger.info(
                f"Started cleanup loop (every {self._config.timeouts.cleanup_interval_minutes} minutes)"
            )

    async def on_reaction_add(self, reaction: discord.Reaction, user: discord.User):
        """Handle reaction added to a message."""
        # Ignore bot's own reactions
        if user.bot:
            return

        # Extract role IDs if user is a Member (has roles)
        user_roles = None
        if isinstance(user, discord.Member):
            user_roles = [str(role.id) for role in user.roles]

        logger.info(
            f"➕ Reaction added: {reaction.emoji} on message {reaction.message.id} by {user.name} (ID: {user.id}, roles: {user_roles})"
        )
        await self._handle_reaction(
            reaction.message.id, str(reaction.emoji), True, str(user.id), user_roles
        )

    async def on_reaction_remove(self, reaction: discord.Reaction, user: discord.User):
        """Handle reaction removed from a message."""
        # Ignore bot's own reactions
        if user.bot:
            return

        # Extract role IDs if user is a Member (has roles)
        user_roles = None
        if isinstance(user, discord.Member):
            user_roles = [str(role.id) for role in user.roles]

        logger.info(
            f"➖ Reaction removed: {reaction.emoji} on message {reaction.message.id} by {user.name} (ID: {user.id}, roles: {user_roles})"
        )
        await self._handle_reaction(
            reaction.message.id, str(reaction.emoji), False, str(user.id), user_roles
        )

    async def _handle_reaction(
        self, message_id: int, emoji: str, is_add: bool, user_id: str | None = None, user_roles: list[str] | None = None
    ):
        """Process a reaction event."""
        try:
            executed_suggestion = await self._use_case.process_reaction(
                message_id, emoji, is_add, user_id, user_roles
            )

            if executed_suggestion:
                logger.info(
                    f"✅ Suggestion executed: {executed_suggestion.movie_title}"
                )
        except Exception as e:
            logger.error(f"Error handling reaction: {e}", exc_info=True)

    @tasks.loop()
    async def check_suggestions(self):
        """Periodically check for new suggestions to send (streaming mode with preview)."""
        if not self._channel:
            logger.warning("Channel not available, skipping suggestion check")
            return

        try:
            logger.info("Checking for new suggestions (streaming with preview)...")
            sent_count = 0

            # Use async streaming to process suggestions one at a time without blocking
            async for (
                request,
                command,
            ) in self._use_case.get_new_suggestions_streaming_async():
                # First, fetch the quotes from Kinobot API
                logger.info(f"Fetching quotes for: {request.selection.movie_title}")
                try:
                    image_urls = await self._use_case._request_executor.execute_request(
                        command
                    )
                    logger.info(f"✓ Got {len(image_urls)} quote images from Kinobot")
                except Exception as e:
                    logger.error(f"Failed to fetch quotes: {e}")
                    continue

                # Display the message in console
                self._display_message_preview(request, command, image_urls)

                # Now send to Discord WITH the images
                await self._send_suggestion(request, command, image_urls)
                sent_count += 1

                # Small delay between messages
                await asyncio.sleep(self._config.timeouts.message_delay_seconds)

            if sent_count > 0:
                logger.info(f"Sent {sent_count} new suggestions")
            else:
                logger.info("No new suggestions to send")
        except Exception as e:
            logger.error(f"Error checking suggestions: {e}", exc_info=True)

    def _display_message_preview(
        self, request: DialogueRequestModel, command: str, image_urls: list[str]
    ):
        """Display a preview of the message in the console."""
        print("\n" + "=" * 80)
        print("📨 PREVIEW: Message to be sent to Discord")
        print("=" * 80)
        print()
        print(f"🎬 Movie: {request.selection.movie_title}")
        print()
        print("💬 Dialogue:")
        for sub in request.selection.subtitle_lines:
            print(f"   [{sub.index}] {sub.content}")
        print()
        print(f"⌨️  Command: {command}")
        print()
        if request.selection.reasoning:
            print("💡 Why this dialogue?")
            print(f"   {request.selection.reasoning}")
            print()
        print(f"🖼️  Quote Images ({len(image_urls)}):")
        for i, url in enumerate(image_urls, 1):
            print(f"   {i}. {url}")
        print()
        print(f"⏱️  Expires in {self._config.timeouts.suggestion_timeout_hours} hours")
        print(
            f"👍 Need {self._config.reactions.approval_threshold} {self._config.reactions.positive_emoji} reactions to approve"
        )
        print("=" * 80)
        print()

    @tasks.loop()
    async def cleanup_expired(self):
        """Periodically clean up expired suggestions."""
        if not self._channel:
            return

        try:
            expired_ids = self._use_case.cleanup_expired()

            for message_id in expired_ids:
                try:
                    message = await self._channel.fetch_message(message_id)
                    await message.delete()
                    logger.debug(f"Deleted expired message {message_id}")
                except discord.NotFound:
                    logger.debug(f"Message {message_id} already deleted")
                except Exception as e:
                    logger.warning(f"Failed to delete message {message_id}: {e}")
        except Exception as e:
            logger.error(f"Error cleaning up expired suggestions: {e}", exc_info=True)

    async def _send_suggestion(
        self, request: DialogueRequestModel, command: str, image_urls: list[str]
    ):
        """Send a suggestion message to Discord with preview images."""
        # Post the quote images FIRST
        for i, url in enumerate(image_urls, 1):
            await self._channel.send(f"**Preview {i}/{len(image_urls)}:** {url}")
            # Small delay to avoid rate limiting
            if i < len(image_urls):
                await asyncio.sleep(0.5)

        # Build embed
        embed = discord.Embed(
            title=f"💬 {request.selection.movie_title}",
            description=self._format_dialogue(request),
            color=discord.Color.blue(),
        )

        embed.add_field(name="Command", value=f"`{command}`", inline=False)

        if request.selection.reasoning:
            embed.add_field(
                name="Why this dialogue?",
                value=request.selection.reasoning[:1024],  # Discord limit
                inline=False,
            )

        # Use configured emojis in footer
        embed.set_footer(
            text=f"React with {self._config.reactions.positive_emoji} to approve "
            f"({self._config.reactions.approval_threshold} needed). "
            f"Expires in {self._config.timeouts.suggestion_timeout_hours} hours."
        )

        # Send embed message
        message = await self._channel.send(embed=embed)

        # Add reaction buttons using configured emojis
        await message.add_reaction(self._config.reactions.positive_emoji)
        await message.add_reaction(self._config.reactions.negative_emoji)

        # Track suggestion
        dialogue_hash = self._hash_dialogue(request)
        self._use_case._tracker.mark_suggestion_sent(
            request.selection.movie_id,
            dialogue_hash,
            message.id,
            request.selection.movie_title,
            command,
        )

        logger.info(
            f"Sent suggestion with {len(image_urls)} preview images: {request.selection.movie_title} (ID: {message.id})"
        )

    def _format_dialogue(self, request: DialogueRequestModel) -> str:
        """Format dialogue for display."""
        lines = []
        for sub in request.selection.subtitle_lines:
            lines.append(f"**[{sub.index}]** {sub.content}")
        return "\n".join(lines)

    def _hash_dialogue(self, request: DialogueRequestModel) -> str:
        """Create hash for dialogue."""
        indices = [str(sub.index) for sub in request.selection.subtitle_lines]
        return f"{request.selection.movie_id}:{'_'.join(indices)}"


# ============================================================================
# INFRASTRUCTURE - REQUEST EXECUTOR
# ============================================================================


class KinobotRequestExecutor:
    """
    Implementation of IRequestExecutor using Kinobot REST API.

    Follows SRP: Only responsible for executing requests via API.
    """

    def __init__(self, api_client):
        """
        Initialize executor.

        Args:
            api_client: KinobotAPIClient instance
        """
        self._api_client = api_client

    async def execute_request(self, command: str) -> list[str]:
        """
        Execute a request command and return image URLs.

        Args:
            command: Request command string

        Returns:
            List of image URLs
        """
        logger.info(f"Executing request: {command}")

        # Run in executor to avoid blocking
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None, self._api_client.process_request, command
        )

        logger.info(f"Request executed, got {len(result.image_uris)} images")
        return result.image_uris


# ============================================================================
# INFRASTRUCTURE - JSON TRACKER
# ============================================================================


class JSONSuggestionTracker:
    """
    JSON file-based implementation of ISuggestionTracker.

    Follows SRP: Only responsible for tracking suggestion state.
    """

    def __init__(self, tracker_file: str | Path, timeout_hours: int = 3):
        """
        Initialize tracker.

        Args:
            tracker_file: Path to JSON tracking file
            timeout_hours: Hours before suggestions expire
        """
        self._file = Path(tracker_file)
        self._timeout_hours = timeout_hours
        self._file.parent.mkdir(parents=True, exist_ok=True)

        # Initialize file if it doesn't exist
        if not self._file.exists():
            self._save_data({"sent": {}, "active": []})

        logger.info(f"Initialized suggestion tracker at: {self._file}")

    def _load_data(self) -> dict:
        """Load data from JSON file."""
        try:
            with open(self._file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load tracker data: {e}")
            return {"sent": {}, "active": []}

    def _save_data(self, data: dict) -> None:
        """Save data to JSON file."""
        try:
            with open(self._file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to save tracker data: {e}")
            raise

    def is_suggestion_sent(self, movie_id: str, dialogue_hash: str) -> bool:
        """Check if a suggestion was already sent."""
        data = self._load_data()
        sent = data.get("sent", {})

        if movie_id not in sent:
            return False

        return dialogue_hash in sent[movie_id]

    def mark_suggestion_sent(
        self,
        movie_id: str,
        dialogue_hash: str,
        message_id: int,
        movie_title: str,
        command: str,
    ) -> None:
        """Mark a suggestion as sent."""
        data = self._load_data()

        # Update sent tracking
        if movie_id not in data["sent"]:
            data["sent"][movie_id] = []

        if dialogue_hash not in data["sent"][movie_id]:
            data["sent"][movie_id].append(dialogue_hash)

        # Add to active suggestions
        expires_at = datetime.now() + timedelta(hours=self._timeout_hours)

        active_suggestion = {
            "message_id": message_id,
            "movie_id": movie_id,
            "movie_title": movie_title,
            "dialogue_hash": dialogue_hash,
            "command": command,
            "sent_at": datetime.now().isoformat(),
            "expires_at": expires_at.isoformat(),
            "thumbs_up_count": 0,
            "thumbs_down_count": 0,
            "executed": False,
        }

        data["active"].append(active_suggestion)

        self._save_data(data)
        logger.debug(f"Marked suggestion sent: {movie_id} - {dialogue_hash}")

    def get_active_suggestions(self) -> list[SuggestionMessage]:
        """Get all active (non-expired) suggestions."""
        data = self._load_data()
        active = data.get("active", [])

        suggestions = []
        for item in active:
            # Parse dates
            sent_at = datetime.fromisoformat(item["sent_at"])
            expires_at = datetime.fromisoformat(item["expires_at"])

            # Skip expired
            if datetime.now() > expires_at:
                continue

            suggestions.append(
                SuggestionMessage(
                    message_id=item["message_id"],
                    movie_id=item["movie_id"],
                    movie_title=item.get("movie_title", "Unknown"),
                    dialogue_request=None,  # Not needed for tracking
                    command=item.get("command", ""),
                    sent_at=sent_at,
                    expires_at=expires_at,
                    thumbs_up_count=item.get("thumbs_up_count", 0),
                    thumbs_down_count=item.get("thumbs_down_count", 0),
                    executed=item.get("executed", False),
                )
            )

        return suggestions

    def update_suggestion(
        self, message_id: int, thumbs_up: int, thumbs_down: int, executed: bool
    ) -> None:
        """Update suggestion reaction counts and execution status."""
        data = self._load_data()
        active = data.get("active", [])

        for item in active:
            if item["message_id"] == message_id:
                item["thumbs_up_count"] = thumbs_up
                item["thumbs_down_count"] = thumbs_down
                item["executed"] = executed
                break

        self._save_data(data)
        logger.debug(
            f"Updated suggestion {message_id}: 👍 {thumbs_up} ❌ {thumbs_down}"
        )

    def remove_expired_suggestions(self, current_time: datetime) -> list[int]:
        """Remove expired suggestions and return their message IDs."""
        data = self._load_data()
        active = data.get("active", [])

        expired_ids = []
        remaining = []

        for item in active:
            expires_at = datetime.fromisoformat(item["expires_at"])

            if current_time > expires_at:
                expired_ids.append(item["message_id"])
                logger.debug(f"Removing expired suggestion: {item['message_id']}")
            else:
                remaining.append(item)

        data["active"] = remaining
        self._save_data(data)

        return expired_ids


# ============================================================================
# INFRASTRUCTURE - APPROVAL CALLBACKS
# ============================================================================


class LoggingApprovalCallback:
    """
    Simple logging implementation of IApprovalCallback.

    Can be replaced with actual implementation later.
    """

    async def on_suggestion_approved(
        self, suggestion: SuggestionMessage, image_urls: list[str], context: ApprovalContext
    ) -> None:
        """Log approval event."""
        if context.approval_type == "instant_user":
            logger.info(
                f"✅ Suggestion instantly approved by privileged user {context.user_id}: {suggestion.movie_title} "
                f"(Message ID: {suggestion.message_id})"
            )
        elif context.approval_type == "instant_role":
            logger.info(
                f"✅ Suggestion instantly approved by user with privileged role: {suggestion.movie_title} "
                f"(Message ID: {suggestion.message_id})"
            )
        else:
            logger.info(
                f"✅ Suggestion approved by threshold ({context.thumbs_up_count} 👍): {suggestion.movie_title} "
                f"(Message ID: {suggestion.message_id})"
            )
        logger.info(f"Generated {len(image_urls)} images:")
        for url in image_urls:
            logger.info(f"  - {url}")


class DiscordApprovalCallback:
    """
    Discord implementation of IApprovalCallback that posts approved images to a channel.

    Follows SRP: Only responsible for posting approval messages to Discord.
    """

    def __init__(self, channel: discord.TextChannel):
        """
        Initialize callback with Discord channel.

        Args:
            channel: Discord channel to post approved images to
        """
        self._channel = channel

    async def on_suggestion_approved(
        self, suggestion: SuggestionMessage, image_urls: list[str], context: ApprovalContext
    ) -> None:
        """
        Post approved suggestion images to Discord channel.

        Args:
            suggestion: The approved suggestion
            image_urls: Generated image URLs from Kinobot
            context: Context about how the approval happened
        """
        logger.info(
            f"✅ Posting approved suggestion to Discord: {suggestion.movie_title} "
            f"(Message ID: {suggestion.message_id})"
        )

        try:
            # Create description based on approval type
            if context.approval_type == "instant_user":
                description = f"⚡ **Instantly approved** by privileged user!"
            elif context.approval_type == "instant_role":
                description = f"⚡ **Instantly approved** by user with privileged role!"
            else:
                description = f"This suggestion received **{context.thumbs_up_count}** 👍 and **{context.thumbs_down_count}** ❌!"

            # Create embed for the approval
            embed = discord.Embed(
                title=f"✅ Approved: {suggestion.movie_title}",
                description=description,
                color=discord.Color.green(),
            )

            embed.add_field(
                name="Command",
                value=f"`{suggestion.command}`",
                inline=False,
            )

            # Add link to original suggestion message
            embed.add_field(
                name="Original Suggestion",
                value=f"[Jump to message](https://discord.com/channels/@me/{self._channel.id}/{suggestion.message_id})",
                inline=False,
            )

            # Post the embed first
            await self._channel.send(embed=embed)

            ## Post each image URL (Discord will auto-embed them)
            # for i, url in enumerate(image_urls, 1):
            #    await self._channel.send(f"**Image {i}/{len(image_urls)}:** {url}")
            #    # Small delay to avoid rate limiting
            #    if i < len(image_urls):
            #       await asyncio.sleep(0.5)

            # logger.info(f"Successfully posted {len(image_urls)} images to Discord")

        except discord.HTTPException as e:
            logger.error(f"Failed to post approval to Discord: {e}", exc_info=True)
        except Exception as e:
            logger.error(f"Unexpected error posting approval: {e}", exc_info=True)


class KinobotRequestApprovalCallback:
    """
    Implementation of IApprovalCallback that creates/verifies requests AND posts images to Discord.

    Follows SRP: Only responsible for handling the approval workflow (create request + post images).
    Follows DIP: Depends on the KinobotAPIClient abstraction and Discord channel.
    """

    def __init__(
        self,
        api_client,
        channel: discord.TextChannel,
        user_id: str,
        username: str = "mr kino",
    ):
        """
        Initialize callback with Kinobot API client and Discord channel.

        Args:
            api_client: KinobotAPIClient instance
            channel: Discord channel to post images to
            user_id: User ID to use when creating requests
            username: Username to use when creating requests (default: "mr kino")
        """
        self._api_client = api_client
        self._channel = channel
        self._user_id = user_id
        self._username = username

    async def on_suggestion_approved(
        self, suggestion: SuggestionMessage, image_urls: list[str], context: ApprovalContext
    ) -> None:
        """
        Create/verify a Kinobot request and post images to Discord.

        Args:
            suggestion: The approved suggestion
            image_urls: Generated image URLs from Kinobot (already processed)
            context: Context about how the approval happened
        """
        request_id = str(uuid.uuid4())

        logger.info(f"📝 Processing approval for: {suggestion.movie_title}")

        try:
            # Send confirmation message based on approval type
            if context.approval_type == "instant_user":
                await self._channel.send(
                    f"⚡ **Instantly approved by privileged user!** Creating request for **{suggestion.movie_title}**..."
                )
            elif context.approval_type == "instant_role":
                await self._channel.send(
                    f"⚡ **Instantly approved by privileged role!** Creating request for **{suggestion.movie_title}**..."
                )
            else:
                await self._channel.send(
                    f"✅ **Approved with {context.thumbs_up_count} 👍!** Creating request for **{suggestion.movie_title}**..."
                )

            # Create request
            loop = asyncio.get_event_loop()
            logger.info(f"Creating request {request_id}...")
            create_response = await loop.run_in_executor(
                None,
                self._api_client.create_request,
                request_id,
                self._user_id,
                suggestion.command,
                self._username,
            )
            logger.info(f"✅ Request created: {create_response.get('id', request_id)}")

            # Verify request
            logger.info(f"Verifying request {request_id}...")
            verify_response = await loop.run_in_executor(
                None,
                self._api_client.verify_request,
                request_id,
            )
            logger.info(f"✅ Request verified: {verify_response.get('id', request_id)}")

            # Post images
            await self._post_images_to_discord(suggestion, image_urls, context)

        except Exception as e:
            logger.error(f"❌ Approval failed: {e}", exc_info=True)
            await self._channel.send(
                f"❌ **Error:** Failed to process {suggestion.movie_title}"
            )
            raise

    async def _post_images_to_discord(
        self, suggestion: SuggestionMessage, image_urls: list[str], context: ApprovalContext
    ) -> None:
        """
        Post approved images to Discord channel.

        Args:
            suggestion: The approved suggestion
            image_urls: Generated image URLs from Kinobot
            context: Context about how the approval happened
        """
        logger.info(
            f"📤 Posting {len(image_urls)} images to Discord for: {suggestion.movie_title}"
        )

        try:
            # Create description based on approval type
            if context.approval_type == "instant_user":
                description = f"⚡ **Instantly approved** by privileged user!"
            elif context.approval_type == "instant_role":
                description = f"⚡ **Instantly approved** by user with privileged role!"
            else:
                description = f"This suggestion received **{context.thumbs_up_count}** 👍 and **{context.thumbs_down_count}** ❌!"

            # Create embed for the approval
            embed = discord.Embed(
                title=f"✅ Approved: {suggestion.movie_title}",
                description=description,
                color=discord.Color.green(),
            )

            embed.add_field(
                name="Command",
                value=f"`{suggestion.command}`",
                inline=False,
            )

            # Add link to original suggestion message
            embed.add_field(
                name="Original Suggestion",
                value=f"[Jump to message](https://discord.com/channels/@me/{self._channel.id}/{suggestion.message_id})",
                inline=False,
            )

            # Post the embed first
            await self._channel.send(embed=embed)

            # Post each image URL (Discord will auto-embed them)
            #    for i, url in enumerate(image_urls, 1):
            #       await self._channel.send(f"**Image {i}/{len(image_urls)}:** {url}")
            #      # Small delay to avoid rate limiting
            #     if i < len(image_urls):
            #        await asyncio.sleep(0.5)

            logger.info(f"✅ Successfully posted {len(image_urls)} images to Discord")

        except discord.HTTPException as e:
            logger.error(f"Failed to post images to Discord: {e}", exc_info=True)
            raise
        except Exception as e:
            logger.error(f"Unexpected error posting images: {e}", exc_info=True)
            raise


# ============================================================================
# FACTORY
# ============================================================================


def create_discord_suggestion_bot(
    config: BotConfiguration,
    dialogue_creator: CreateDialogueRequest,
    api_client,
    tracker_file: str | Path,
    approval_callback: IApprovalCallback | None = None,
) -> DiscordSuggestionBot:
    """
    Factory function to create a fully configured Discord suggestion bot.

    Args:
        config: Bot configuration (Pydantic model)
        dialogue_creator: CreateDialogueRequest use case
        api_client: KinobotAPIClient instance
        tracker_file: Path to JSON tracking file
        approval_callback: Callback for approved suggestions (optional)

    Returns:
        Configured DiscordSuggestionBot instance
    """
    # Create infrastructure
    request_executor = KinobotRequestExecutor(api_client)
    suggestion_tracker = JSONSuggestionTracker(
        tracker_file=tracker_file,
        timeout_hours=config.timeouts.suggestion_timeout_hours,
    )

    if approval_callback is None:
        approval_callback = LoggingApprovalCallback()

    # Create use case
    use_case = SendDialogueSuggestions(
        dialogue_creator=dialogue_creator,
        request_executor=request_executor,
        suggestion_tracker=suggestion_tracker,
        approval_callback=approval_callback,
        reaction_config=config.reactions,
        timeout_hours=config.timeouts.suggestion_timeout_hours,
    )

    # Create bot
    bot = DiscordSuggestionBot(use_case=use_case, config=config)

    return bot
