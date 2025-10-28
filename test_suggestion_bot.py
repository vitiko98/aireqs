#!/usr/bin/env python3
"""
Test script for the Discord dialogue suggestion bot use case logic.

This script tests the core business logic (reactions, tracking, expiration)
WITHOUT Discord integration. It uses real API calls to DeepSeek, TMDB, and Kinobot.

Usage:
    python test_suggestion_bot.py [--config CONFIG_FILE]

Arguments:
    --config: Path to YAML configuration file (default: suggester.test.yaml)
"""

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from dynaconf import Dynaconf

from aireqs.request_suggestions import (
    ReactionConfiguration,
    SendDialogueSuggestions,
    SuggestionMessage,
    JSONSuggestionTracker,
    KinobotRequestExecutor,
    KinobotRequestApprovalCallback,
)
from aireqs.request_creator import (
    DialogueRequestModel,
    create_dialogue_request_service,
    LoggingAnnouncer,
)
from aireqs.rest_client import KinobotAPIClientFactory
from aireqs.popular_movies import TMDBContentProviderFactory


def setup_logging(level: str) -> None:
    """Configure logging for the test."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def parse_arguments() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Test dialogue suggestion bot use case logic (no Discord)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("suggester.test.yaml"),
        help="Path to YAML configuration file (default: suggester.test.yaml)",
    )
    
    return parser.parse_args()


# ============================================================================
# TEST IMPLEMENTATIONS
# ============================================================================


class TestApprovalCallback:
    """Test implementation that tracks approvals without posting to Discord."""

    def __init__(self):
        self.approved_suggestions: list[tuple[SuggestionMessage, list[str]]] = []

    async def on_suggestion_approved(
        self, suggestion: SuggestionMessage, image_urls: list[str]
    ) -> None:
        """Track approved suggestions."""
        self.approved_suggestions.append((suggestion, image_urls))
        
        logging.info("=" * 80)
        logging.info("✅ SUGGESTION APPROVED!")
        logging.info(f"Movie: {suggestion.movie_title}")
        logging.info(f"Command: {suggestion.command}")
        logging.info(f"Message ID: {suggestion.message_id}")
        logging.info(f"Thumbs up: {suggestion.thumbs_up_count}")
        logging.info(f"Thumbs down: {suggestion.thumbs_down_count}")
        logging.info(f"Images generated: {len(image_urls)}")
        for url in image_urls:
            logging.info(f"  - {url}")
        logging.info("=" * 80)


# ============================================================================
# TEST SCENARIOS
# ============================================================================


class TestScenario:
    """Base class for test scenarios."""

    def __init__(self, name: str):
        self.name = name
        self.logger = logging.getLogger(f"TestScenario.{name}")

    async def run(
        self,
        use_case: SendDialogueSuggestions,
        tracker: JSONSuggestionTracker,
        callback: TestApprovalCallback,
        reaction_config: ReactionConfiguration,
    ) -> bool:
        """
        Run the test scenario.
        
        Returns:
            True if test passed, False otherwise
        """
        raise NotImplementedError


class BasicApprovalScenario(TestScenario):
    """Test basic approval workflow with enough positive reactions."""

    def __init__(self):
        super().__init__("BasicApproval")

    async def run(
        self,
        use_case: SendDialogueSuggestions,
        tracker: JSONSuggestionTracker,
        callback: TestApprovalCallback,
        reaction_config: ReactionConfiguration,
    ) -> bool:
        self.logger.info("Starting basic approval test...")
        
        # Get suggestions using async streaming
        self.logger.info("Fetching suggestions from APIs (async streaming mode)...")
        suggestions = []
        async for request, command in use_case.get_new_suggestions_streaming_async():
            self.logger.info(f"Got suggestion from: {request.selection.movie_title}")
            suggestions.append((request, command))
            # In real bot, message would be sent here immediately
            break  # Just need one for this test
        
        if not suggestions:
            self.logger.error("No suggestions generated")
            return False
        
        request, command = suggestions[0]
        self.logger.info(f"Testing with: {request.selection.movie_title}")
        
        # Simulate tracking the suggestion
        message_id = 12345
        dialogue_hash = use_case._hash_dialogue(request)
        tracker.mark_suggestion_sent(
            request.selection.movie_id,
            dialogue_hash,
            message_id,
            request.selection.movie_title,
            command,
        )
        
        # Simulate positive reactions (reach threshold)
        approval_threshold = reaction_config.approval_threshold
        result = None
        for i in range(approval_threshold):
            self.logger.info(f"Adding positive reaction {i + 1}/{approval_threshold}")
            result = await use_case.process_reaction(message_id, reaction_config.positive_emoji, True)
            
            # Check intermediate results
            if i < approval_threshold - 1:
                # Should NOT be approved yet
                if result is not None:
                    self.logger.error(f"Unexpected approval at reaction {i + 1}/{approval_threshold}")
                    return False
            else:
                # Should be approved on last reaction
                self.logger.info("Threshold reached, executing request via Kinobot API...")
                if result is None:
                    self.logger.error("Expected approval but got None")
                    return False
                if not result.executed:
                    self.logger.error("Expected executed=True")
                    return False
        
        # Check callback was called
        if len(callback.approved_suggestions) != 1:
            self.logger.error(
                f"Expected 1 approval, got {len(callback.approved_suggestions)}"
            )
            return False
        
        self.logger.info("✅ Basic approval test passed")
        return True


class ReactionRemovalScenario(TestScenario):
    """Test that removing reactions prevents approval."""

    def __init__(self):
        super().__init__("ReactionRemoval")

    async def run(
        self,
        use_case: SendDialogueSuggestions,
        tracker: JSONSuggestionTracker,
        callback: TestApprovalCallback,
        reaction_config: ReactionConfiguration,
    ) -> bool:
        self.logger.info("Starting reaction removal test...")
        
        # Get suggestions using async streaming
        suggestions = []
        async for request, command in use_case.get_new_suggestions_streaming_async():
            suggestions.append((request, command))
            break  # Just need one
        
        if not suggestions:
            self.logger.error("No suggestions generated")
            return False
        
        request, command = suggestions[0]
        message_id = 12346
        dialogue_hash = use_case._hash_dialogue(request)
        
        tracker.mark_suggestion_sent(
            request.selection.movie_id,
            dialogue_hash,
            message_id,
            request.selection.movie_title,
            command,
        )
        
        # Add reactions
        self.logger.info("Adding 2 positive reactions")
        await use_case.process_reaction(message_id, reaction_config.positive_emoji, True)
        await use_case.process_reaction(message_id, reaction_config.positive_emoji, True)
        
        # Remove one
        self.logger.info("Removing 1 positive reaction")
        await use_case.process_reaction(message_id, reaction_config.positive_emoji, False)
        
        # Add one more (should be at 2, not 3)
        self.logger.info("Adding 1 more positive reaction")
        result = await use_case.process_reaction(message_id, reaction_config.positive_emoji, True)
        
        if result is not None:
            self.logger.error("Should not have approved with only 2 reactions")
            return False
        
        # Verify count
        active = tracker.get_active_suggestions()
        suggestion = next((s for s in active if s.message_id == message_id), None)
        
        if suggestion is None:
            self.logger.error("Suggestion not found in active list")
            return False
        
        if suggestion.thumbs_up_count != 2:
            self.logger.error(f"Expected 2 reactions, got {suggestion.thumbs_up_count}")
            return False
        
        self.logger.info("✅ Reaction removal test passed")
        return True


class NegativeReactionsScenario(TestScenario):
    """Test that negative reactions are tracked but don't block approval."""

    def __init__(self):
        super().__init__("NegativeReactions")

    async def run(
        self,
        use_case: SendDialogueSuggestions,
        tracker: JSONSuggestionTracker,
        callback: TestApprovalCallback,
        reaction_config: ReactionConfiguration,
    ) -> bool:
        self.logger.info("Starting negative reactions test...")
        
        # Get suggestions using async streaming
        suggestions = []
        async for request, command in use_case.get_new_suggestions_streaming_async():
            suggestions.append((request, command))
            break  # Just need one
        
        if not suggestions:
            self.logger.error("No suggestions generated")
            return False
        
        request, command = suggestions[0]
        message_id = 12347
        dialogue_hash = use_case._hash_dialogue(request)
        
        tracker.mark_suggestion_sent(
            request.selection.movie_id,
            dialogue_hash,
            message_id,
            request.selection.movie_title,
            command,
        )
        
        # Add negative reactions
        self.logger.info("Adding 2 negative reactions")
        await use_case.process_reaction(message_id, reaction_config.negative_emoji, True)
        await use_case.process_reaction(message_id, reaction_config.negative_emoji, True)
        
        # Add positive reactions (should still approve)
        self.logger.info("Adding 3 positive reactions")
        result = None
        for i in range(3):
            result = await use_case.process_reaction(message_id, reaction_config.positive_emoji, True)
        
        if result is None:
            self.logger.error("Should have approved despite negative reactions")
            return False
        
        # Verify counts
        if result.thumbs_up_count != 3:
            self.logger.error(f"Expected 3 positive, got {result.thumbs_up_count}")
            return False
        
        if result.thumbs_down_count != 2:
            self.logger.error(f"Expected 2 negative, got {result.thumbs_down_count}")
            return False
        
        self.logger.info("✅ Negative reactions test passed")
        return True


class ExpirationScenario(TestScenario):
    """Test that expired suggestions are cleaned up."""

    def __init__(self):
        super().__init__("Expiration")

    async def run(
        self,
        use_case: SendDialogueSuggestions,
        tracker: JSONSuggestionTracker,
        callback: TestApprovalCallback,
        reaction_config: ReactionConfiguration,
    ) -> bool:
        self.logger.info("Starting expiration test...")
        
        # Get suggestions using async streaming
        suggestions = []
        async for request, command in use_case.get_new_suggestions_streaming_async():
            suggestions.append((request, command))
            break  # Just need one
        
        if not suggestions:
            self.logger.error("No suggestions generated")
            return False
        
        request, command = suggestions[0]
        message_id = 12348
        dialogue_hash = use_case._hash_dialogue(request)
        
        # Mark as sent
        tracker.mark_suggestion_sent(
            request.selection.movie_id,
            dialogue_hash,
            message_id,
            request.selection.movie_title,
            command,
        )
        
        # Verify it's active
        active_before = tracker.get_active_suggestions()
        if len(active_before) == 0:
            self.logger.error("Suggestion should be active")
            return False
        
        # Simulate time passing (4 hours, timeout is 3)
        future_time = datetime.now() + timedelta(hours=4)
        
        self.logger.info("Simulating 4 hours passing...")
        expired_ids = tracker.remove_expired_suggestions(future_time)
        
        if message_id not in expired_ids:
            self.logger.error("Message should have expired")
            return False
        
        # Verify it's no longer active
        active_after = tracker.get_active_suggestions()
        if any(s.message_id == message_id for s in active_after):
            self.logger.error("Expired suggestion still in active list")
            return False
        
        self.logger.info("✅ Expiration test passed")
        return True


class DuplicatePreventionScenario(TestScenario):
    """Test that duplicate suggestions are not sent."""

    def __init__(self):
        super().__init__("DuplicatePrevention")

    async def run(
        self,
        use_case: SendDialogueSuggestions,
        tracker: JSONSuggestionTracker,
        callback: TestApprovalCallback,
        reaction_config: ReactionConfiguration,
    ) -> bool:
        self.logger.info("Starting duplicate prevention test...")
        
        # Get suggestions using async streaming (first batch)
        suggestions_1 = []
        async for request, command in use_case.get_new_suggestions_streaming_async():
            self.logger.info(f"First call: got suggestion from {request.selection.movie_title}")
            suggestions_1.append((request, command))
        
        if not suggestions_1:
            self.logger.error("No suggestions generated")
            return False
        
        initial_count = len(suggestions_1)
        self.logger.info(f"First call: {initial_count} suggestions total")
        
        # Mark first one as sent
        request, command = suggestions_1[0]
        message_id = 12349
        dialogue_hash = use_case._hash_dialogue(request)
        
        tracker.mark_suggestion_sent(
            request.selection.movie_id,
            dialogue_hash,
            message_id,
            request.selection.movie_title,
            command,
        )
        
        # Get suggestions again using async streaming
        suggestions_2 = []
        async for request, command in use_case.get_new_suggestions_streaming_async():
            self.logger.info(f"Second call: got suggestion from {request.selection.movie_title}")
            suggestions_2.append((request, command))
        
        second_count = len(suggestions_2)
        self.logger.info(f"Second call: {second_count} suggestions total")
        
        # Should have one less
        if second_count != initial_count - 1:
            self.logger.error(
                f"Expected {initial_count - 1} suggestions, got {second_count}"
            )
            return False
        
        # Verify the sent one is not in the new list
        for req, cmd in suggestions_2:
            if req.selection.movie_id == request.selection.movie_id:
                hash_2 = use_case._hash_dialogue(req)
                if hash_2 == dialogue_hash:
                    self.logger.error("Duplicate suggestion found")
                    return False
        
        self.logger.info("✅ Duplicate prevention test passed")
        return True


# ============================================================================
# TEST RUNNER
# ============================================================================


async def run_all_tests(config_path: Path):
    """Run all test scenarios with real API calls."""
    logger = logging.getLogger("TestRunner")
    logger.info("=" * 80)
    logger.info("TESTING SUGGESTION BOT USE CASE LOGIC (NO DISCORD)")
    logger.info("Using async streaming mode - messages sent after each movie processed")
    logger.info("=" * 80)
    
    # Load configuration with Dynaconf
    settings = Dynaconf(
        settings_files=[str(config_path)],
        environments=False,
    )
    
    logger.info(f"Loaded test configuration from: {config_path}")
    
    # Extract paths
    tracker_file = Path(settings.paths.tracker_file)
    cache_dir = Path(settings.paths.cache_dir)
    
    # Clean up previous test data
    if tracker_file.exists():
        tracker_file.unlink()
        logger.info(f"Cleaned up previous tracker file: {tracker_file}")
    
    cache_dir.mkdir(parents=True, exist_ok=True)
    tracker_file.parent.mkdir(parents=True, exist_ok=True)
    
    # Create announcer
    announcer = LoggingAnnouncer()
    
    # Create content provider factory
    content_provider_factory = TMDBContentProviderFactory()
    
    # Create real dialogue creator using factory
    logger.info("Creating dialogue request service with API clients...")
    dialogue_creator = create_dialogue_request_service(
        deepseek_api_key=settings.api.deepseek_api_key,
        kinobot_base_url=settings.api.kinobot_base_url,
        kinobot_api_key=settings.api.kinobot_api_key,
        content_provider_factory=content_provider_factory,
        content_api_key=settings.api.tmdb_api_key,
        announcer=announcer,
        cache_dir=cache_dir,
        max_subtitle_lines=settings.dialogue.max_subtitle_lines,
        chunk_size=settings.dialogue.chunk_size,
        selections_per_movie=settings.dialogue.selections_per_movie,
    )
    
    # Create real request executor
    logger.info("Creating Kinobot request executor...")
    api_client = KinobotAPIClientFactory.create(
        base_url=settings.api.kinobot_base_url,
        api_key=settings.api.kinobot_api_key,
    )
    request_executor = KinobotRequestExecutor(api_client)
    
    # Create tracker
    tracker = JSONSuggestionTracker(
        tracker_file=tracker_file,
        timeout_hours=settings.timeouts.suggestion_timeout_hours,
    )
    
    # Create callback (use test callback instead of Kinobot callback for tests)
    callback = TestApprovalCallback()
    
    # Create reaction config
    reaction_config = ReactionConfiguration(
        positive_emoji=settings.reactions.positive_emoji,
        negative_emoji=settings.reactions.negative_emoji,
        approval_threshold=settings.reactions.approval_threshold,
    )
    
    # Create use case
    use_case = SendDialogueSuggestions(
        dialogue_creator=dialogue_creator,
        request_executor=request_executor,
        suggestion_tracker=tracker,
        approval_callback=callback,
        reaction_config=reaction_config,
        timeout_hours=settings.timeouts.suggestion_timeout_hours,
    )
    
    # Define test scenarios
    scenarios = [
        BasicApprovalScenario(),
        ReactionRemovalScenario(),
        NegativeReactionsScenario(),
        ExpirationScenario(),
        DuplicatePreventionScenario(),
    ]
    
    # Run tests
    results = []
    for scenario in scenarios:
        logger.info("")
        logger.info("-" * 80)
        logger.info(f"Running: {scenario.name}")
        logger.info("-" * 80)
        
        try:
            # Reset callback for each test
            callback.approved_suggestions.clear()
            
            passed = await scenario.run(
                use_case, 
                tracker, 
                callback, 
                reaction_config,
            )
            results.append((scenario.name, passed))
            
            if passed:
                logger.info(f"✅ {scenario.name} PASSED")
            else:
                logger.error(f"❌ {scenario.name} FAILED")
        except Exception as e:
            logger.error(f"❌ {scenario.name} FAILED with exception: {e}", exc_info=True)
            results.append((scenario.name, False))
    
    # Print summary
    logger.info("")
    logger.info("=" * 80)
    logger.info("TEST SUMMARY")
    logger.info("=" * 80)
    
    passed_count = sum(1 for _, passed in results if passed)
    total_count = len(results)
    
    for name, passed in results:
        status = "✅ PASSED" if passed else "❌ FAILED"
        logger.info(f"{name:30s} {status}")
    
    logger.info("-" * 80)
    logger.info(f"Total: {passed_count}/{total_count} tests passed")
    logger.info("=" * 80)
    
    return passed_count == total_count


def main():
    """Main entry point for tests."""
    # Parse arguments
    args = parse_arguments()
    
    # Setup logging
    setup_logging("INFO")
    
    logger = logging.getLogger(__name__)
    
    try:
        # Run tests
        all_passed = asyncio.run(run_all_tests(args.config))
        
        if all_passed:
            logger.info("🎉 All tests passed!")
            sys.exit(0)
        else:
            logger.error("💥 Some tests failed")
            sys.exit(1)
    except KeyboardInterrupt:
        logger.info("Tests interrupted by user")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
