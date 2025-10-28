"""
Service for creating intelligent requests using AI-powered dialogue selection.

Architecture:
- Domain models: DialogueRequest, DialogueSelection, ChunkCandidate, LLMResponse
- Protocols: ILLMClient, ISubtitleProvider, IDialogueCache, IAnnouncer
- Use case: CreateDialogueRequest
- Infrastructure: DeepSeekClient, JSONDialogueCache
"""

from dataclasses import dataclass
from typing import Protocol, Iterator
import requests
import logging
import json
import os
from pathlib import Path
import time
import hashlib

from pydantic import BaseModel, Field, ValidationError

from .rest_client import Subtitle
from .popular_movies import (
    Movie, 
    GatherTrendingContent, 
    IContentProviderFactory,
    InMemoryContentRepository
)

logger = logging.getLogger(__name__)


# ============================================================================
# PYDANTIC MODELS FOR JSON PARSING
# ============================================================================

class LLMResponse(BaseModel):
    """Pydantic model for parsing LLM JSON responses."""
    line_numbers: list[int] = Field(description="Indices of selected subtitle lines")
    score: float = Field(ge=0.0, le=10.0, description="Quality score from 0-10")
    reason: str = Field(description="Explanation of why this dialogue is memorable")


class DialogueSelectionModel(BaseModel):
    """Pydantic model for dialogue selections."""
    movie_id: str = Field(description="Unique identifier for the movie")
    movie_title: str = Field(description="Title of the movie")
    subtitle_lines: list[Subtitle] = Field(description="Selected subtitle lines")
    reasoning: str | None = Field(default=None, description="Explanation for selection")


class DialogueRequestModel(BaseModel):
    """Pydantic model for dialogue request results."""
    selection: DialogueSelectionModel = Field(description="The dialogue selection")
    raw_response: str = Field(description="Raw LLM response")


# ============================================================================
# DOMAIN MODELS
# ============================================================================

@dataclass
class DialogueSelection:
    """Represents a selected dialogue from subtitles."""
    movie_id: str
    movie_title: str
    subtitle_lines: list[Subtitle]
    reasoning: str | None = None
    
    def to_pydantic(self) -> DialogueSelectionModel:
        """Convert to Pydantic model."""
        return DialogueSelectionModel(
            movie_id=self.movie_id,
            movie_title=self.movie_title,
            subtitle_lines=self.subtitle_lines,
            reasoning=self.reasoning
        )


@dataclass
class DialogueRequest:
    """Result of creating a dialogue request."""
    selection: DialogueSelection
    raw_response: str
    
    def to_pydantic(self) -> DialogueRequestModel:
        """Convert to Pydantic model."""
        return DialogueRequestModel(
            selection=self.selection.to_pydantic(),
            raw_response=self.raw_response
        )


@dataclass
class ChunkCandidate:
    """A candidate dialogue from a subtitle chunk."""
    subtitle_lines: list[Subtitle]
    reasoning: str
    score: float  # Quality score from 0-10


@dataclass
class CachedDialogue:
    """Cached dialogue selection data."""
    movie_id: str
    movie_title: str
    subtitle_indices: list[int]
    reasoning: str
    score: float


# ============================================================================
# PROTOCOLS (INTERFACES)
# ============================================================================

class ILLMClient(Protocol):
    """Interface for Large Language Model API clients."""
    
    def generate_completion(self, prompt: str, system_prompt: str | None = None) -> str:
        """Generate a completion from the LLM."""
        ...


class ISubtitleProvider(Protocol):
    """Interface for fetching subtitles."""
    
    def get_subtitles(self, media_id: str) -> list[Subtitle]:
        """Get subtitles for a media item."""
        ...


class IDialogueCache(Protocol):
    """Interface for caching dialogue selections."""
    
    def get_cached_dialogues(self, movie_id: str) -> list[CachedDialogue]:
        """Retrieve cached dialogues for a movie."""
        ...
    
    def save_dialogues(self, movie_id: str, dialogues: list[CachedDialogue]) -> None:
        """Save dialogues to cache."""
        ...
    
    def clear_cache(self, movie_id: str | None = None) -> None:
        """Clear cache for a specific movie or all movies."""
        ...


class IAnnouncer(Protocol):
    """Interface for announcing errors and warnings during processing."""
    
    def announce_error(self, message: str, exception: Exception | None = None) -> None:
        """Announce an error that occurred during processing."""
        ...
    
    def announce_warning(self, message: str) -> None:
        """Announce a warning during processing."""
        ...
    
    def announce_info(self, message: str) -> None:
        """Announce informational message."""
        ...


# ============================================================================
# USE CASE
# ============================================================================

class CreateDialogueRequest:
    """
    Use case for creating intelligent dialogue requests using AI.
    
    Follows SRP: Only orchestrates dialogue selection process.
    Follows DIP: Depends on abstractions for LLM, subtitles, cache, and announcer.
    
    Processes subtitles in chunks to avoid overwhelming the LLM with too much data.
    Returns multiple dialogue selections per movie.
    Gracefully handles errors via injected announcer.
    Gets movies from GatherTrendingContent use case.
    
    Now yields results incrementally as they become available.
    """
    
    def __init__(
        self,
        llm_client: ILLMClient,
        subtitle_provider: ISubtitleProvider,
        announcer: IAnnouncer,
        trending_content: GatherTrendingContent,
        cache: IDialogueCache | None = None,
        max_subtitle_lines: int = 5,
        chunk_size: int = 150,
        selections_per_movie: int = 7
    ):
        self._llm = llm_client
        self._subtitle_provider = subtitle_provider
        self._announcer = announcer
        self._trending_content = trending_content
        self._cache = cache
        self._max_lines = max_subtitle_lines
        self._chunk_size = chunk_size
        self._selections_per_movie = selections_per_movie
    
    def execute(self) -> list[DialogueRequestModel]:
        """
        Process all trending movies and create dialogue requests.
        
        Returns:
            List of DialogueRequestModel Pydantic objects (multiple per movie)
        """
        return list(self.execute_streaming())
    
    def execute_streaming(self) -> Iterator[DialogueRequestModel]:
        """
        Process all trending movies and yield dialogue requests as they become available.
        
        This allows consumers to process results incrementally without waiting for all movies.
        
        Yields:
            DialogueRequestModel Pydantic objects as they are created
        """
        # Gather trending content
        self._announcer.announce_info("Gathering trending movies...")
        result = self._trending_content.execute()
        
        # Combine trending and popular movies
        all_movies = result.trending_movies + result.popular_movies
        
        self._announcer.announce_info(
            f"Processing {len(all_movies)} movies "
            f"({result.trending_movies_count} trending, {result.popular_movies_count} popular)"
        )
        
        total_yielded = 0
        
        for movie in all_movies:
            try:
                # Process movie and yield results as they come
                for request in self._process_movie_streaming(movie):
                    yield request.to_pydantic()
                    total_yielded += 1
                    
            except Exception as e:
                self._announcer.announce_error(
                    f"Failed to process movie {movie.id}",
                    exception=e
                )
                continue
        
        self._announcer.announce_info(f"Total dialogue requests created: {total_yielded}")
    
    def _process_movie_streaming(self, movie: Movie) -> Iterator[DialogueRequest]:
        """
        Process a single movie and yield dialogue requests as they become available.
        
        Yields:
            DialogueRequest objects for this movie
        """
        logger.info(f"Processing movie: {movie.title} (ID: {movie.id})")
        
        # Check cache first
        if self._cache:
            try:
                cached = self._cache.get_cached_dialogues(movie.id)
                if cached and len(cached) >= self._selections_per_movie:
                    self._announcer.announce_info(
                        f"Found {len(cached)} cached dialogues for movie {movie.id}"
                    )
                    # Yield cached results immediately
                    for request in self._convert_cached_to_requests(movie, cached):
                        yield request
                    return
                elif cached:
                    self._announcer.announce_info(
                        f"Found {len(cached)} cached dialogues but need {self._selections_per_movie}, regenerating"
                    )
            except Exception as e:
                self._announcer.announce_warning(
                    f"Failed to retrieve cache for movie {movie.id}: {e}"
                )
        
        # Fetch subtitles with error handling
        try:
            subtitles = self._subtitle_provider.get_subtitles(movie.id)
        except Exception as e:
            self._announcer.announce_error(
                f"Failed to fetch subtitles for movie {movie.id}",
                exception=e
            )
            return
        
        if not subtitles:
            self._announcer.announce_warning(f"No subtitles found for movie {movie.id}")
            return
        
        logger.info(f"Fetched {len(subtitles)} subtitles for movie {movie.id}")
        
        # Split subtitles into chunks
        chunks = self._split_into_chunks(subtitles)
        logger.info(f"Split {len(subtitles)} subtitles into {len(chunks)} chunks")
        
        # Process each chunk and collect candidates
        candidates = []
        failed_chunks = 0
        
        for i, chunk in enumerate(chunks):
            logger.debug(f"Processing chunk {i+1}/{len(chunks)} (size: {len(chunk)} subtitles)")
            try:
                candidate = self._process_chunk(movie, chunk, i)
                if candidate:
                    candidates.append(candidate)
                    logger.debug(f"Chunk {i+1} produced candidate with score {candidate.score}")
                else:
                    failed_chunks += 1
                    self._announcer.announce_warning(f"Chunk {i+1} failed to produce a candidate")
            except Exception as e:
                failed_chunks += 1
                self._announcer.announce_error(
                    f"Error processing chunk {i}",
                    exception=e
                )
                continue
        
        logger.info(f"Processed {len(chunks)} chunks: {len(candidates)} successful, {failed_chunks} failed")
        
        if not candidates:
            self._announcer.announce_warning(f"No valid candidates found for movie {movie.id}")
            return
        
        # Select top N candidates
        top_candidates = self._select_top_candidates(candidates, self._selections_per_movie)
        logger.info(f"Selected {len(top_candidates)} top candidates from {len(candidates)} total")
        
        # Convert candidates to DialogueRequest objects and cache them
        cached_dialogues = []
        
        for idx, candidate in enumerate(top_candidates):
            selection = DialogueSelection(
                movie_id=movie.id,
                movie_title=movie.title,
                subtitle_lines=candidate.subtitle_lines,
                reasoning=candidate.reasoning
            )
            
            request = DialogueRequest(
                selection=selection,
                raw_response=candidate.reasoning
            )
            
            # Prepare for caching
            cached_dialogues.append(CachedDialogue(
                movie_id=movie.id,
                movie_title=movie.title,
                subtitle_indices=[sub.index for sub in candidate.subtitle_lines],
                reasoning=candidate.reasoning,
                score=candidate.score
            ))
            
            logger.debug(f"Created dialogue request {idx+1}/{len(top_candidates)} with score {candidate.score}")
            
            # Yield immediately
            yield request
        
        # Save to cache after all results are yielded
        if self._cache and cached_dialogues:
            try:
                self._cache.save_dialogues(movie.id, cached_dialogues)
                self._announcer.announce_info(
                    f"Cached {len(cached_dialogues)} dialogues for movie {movie.id}"
                )
            except Exception as e:
                self._announcer.announce_warning(
                    f"Failed to save cache for movie {movie.id}: {e}"
                )
        
        logger.info(f"Yielded {len(top_candidates)} dialogue requests for movie {movie.id}")
    
    def _convert_cached_to_requests(self, movie: Movie, cached: list[CachedDialogue]) -> list[DialogueRequest]:
        """
        Convert cached dialogues back to DialogueRequest objects.
        
        Args:
            movie: Movie object
            cached: List of cached dialogues
            
        Returns:
            List of DialogueRequest objects
        """
        results = []
        
        # Fetch subtitles once
        try:
            subtitles = self._subtitle_provider.get_subtitles(movie.id)
            subtitle_map = {sub.index: sub for sub in subtitles}
        except Exception as e:
            self._announcer.announce_error(
                "Failed to fetch subtitles for cached dialogues",
                exception=e
            )
            return []
        
        for cached_dialogue in cached:
            try:
                # Reconstruct subtitle lines from indices
                subtitle_lines = []
                for idx in cached_dialogue.subtitle_indices:
                    if idx in subtitle_map:
                        subtitle_lines.append(subtitle_map[idx])
                    else:
                        self._announcer.announce_warning(
                            f"Subtitle index {idx} not found in movie {movie.id}"
                        )
                
                if not subtitle_lines:
                    self._announcer.announce_warning(
                        f"No valid subtitles found for cached dialogue in movie {movie.id}"
                    )
                    continue
                
                selection = DialogueSelection(
                    movie_id=movie.id,
                    movie_title=movie.title,
                    subtitle_lines=subtitle_lines,
                    reasoning=cached_dialogue.reasoning
                )
                
                results.append(DialogueRequest(
                    selection=selection,
                    raw_response=cached_dialogue.reasoning
                ))
            except Exception as e:
                self._announcer.announce_error(
                    "Failed to convert cached dialogue",
                    exception=e
                )
                continue
        
        return results
    
    def _split_into_chunks(self, subtitles: list[Subtitle]) -> list[list[Subtitle]]:
        """
        Split subtitles into manageable chunks.
        
        Args:
            subtitles: Full list of subtitles
            
        Returns:
            List of subtitle chunks
        """
        chunks = []
        for i in range(0, len(subtitles), self._chunk_size):
            chunk = subtitles[i:i + self._chunk_size]
            chunks.append(chunk)
        return chunks
    
    def _process_chunk(self, movie: Movie, chunk: list[Subtitle], chunk_index: int) -> ChunkCandidate | None:
        """
        Process a single chunk of subtitles with retry logic.
        
        Args:
            movie: Movie object
            chunk: List of subtitles in this chunk
            chunk_index: Index of this chunk
            
        Returns:
            ChunkCandidate or None if processing fails
        """
        max_retries = 3
        retry_count = 0
        base_delay = 2  # seconds
        
        while retry_count < max_retries:
            try:
                prompt = self._build_chunk_prompt(movie, chunk, chunk_index)
                system_prompt = self._build_system_prompt()
                
                logger.debug(f"Attempt {retry_count + 1}/{max_retries} for chunk {chunk_index}")
                response = self._llm.generate_completion(prompt, system_prompt)
                
                # Parse JSON response using Pydantic
                selected_lines, reasoning, score = self._parse_chunk_response(response, chunk)
                
                # Validate we got meaningful results
                if not selected_lines:
                    raise ValueError("No valid subtitle lines selected")
                
                if not reasoning or len(reasoning.strip()) < 10:
                    raise ValueError("Reasoning is too short or empty")
                
                logger.debug(f"Successfully processed chunk {chunk_index} with score {score}")
                
                return ChunkCandidate(
                    subtitle_lines=selected_lines,
                    reasoning=reasoning,
                    score=score
                )
            except Exception as e:
                retry_count += 1
                self._announcer.announce_warning(
                    f"Attempt {retry_count}/{max_retries} failed for chunk {chunk_index}: {e}"
                )
                
                if retry_count >= max_retries:
                    self._announcer.announce_error(
                        f"Failed to process chunk {chunk_index} after {max_retries} attempts",
                        exception=e
                    )
                    return None
                
                # Exponential backoff
                delay = base_delay * (2 ** (retry_count - 1))
                logger.debug(f"Waiting {delay} seconds before retry...")
                time.sleep(delay)
        
        return None
    
    def _build_system_prompt(self) -> str:
        """Build the system prompt for the LLM."""
        return (
            "You are an expert film analyst specializing in memorable dialogue. "
            "Your task is to select SHORT, PUNCHY, and ICONIC dialogue sequences. "
            "Prioritize:\n"
            "- One-liners and brief exchanges (2-5 lines maximum)\n"
            "- Quotable, memorable phrases\n"
            "- Emotionally impactful moments\n"
            "- Famous or culturally significant lines\n\n"
            "ALWAYS respond with valid JSON only. No additional text."
        )
    
    def _build_chunk_prompt(self, movie: Movie, chunk: list[Subtitle], chunk_index: int) -> str:
        """Build the prompt for a specific chunk."""
        subtitle_text = "\n".join([
            f"{i}: {sub.content}" 
            for i, sub in enumerate(chunk)
        ])
        
        return (
            f"Movie: {movie.title}\n"
            f"Chunk: {chunk_index + 1}\n\n"
            f"Find the SHORTEST, most MEMORABLE dialogue (maximum {self._max_lines} lines).  "
            f"Prefer iconic one-liners or brief exchanges.\n\n"
            f"Subtitles:\n{subtitle_text}\n\n"
            f"Respond with JSON only:\n"
            f'{{\n'
            f'  "line_numbers": [0, 1, 2],\n'
            f'  "score": 8.5,\n'
            f'  "reason": "Brief explanation of why this is memorable"\n'
            f'}}'
        )
    
    def _parse_chunk_response(
        self, 
        response: str, 
        chunk: list[Subtitle]
    ) -> tuple[list[Subtitle], str, float]:
        """
        Parse JSON response from LLM using Pydantic with robust error handling.
        
        Returns:
            Tuple of (selected_lines, reasoning, score)
        """
        selected_lines = []
        reasoning = ""
        score = 5.0  # Default score
        
        try:
            # Clean response - remove markdown code blocks if present
            cleaned_response = response.strip()
            if cleaned_response.startswith("```json"):
                cleaned_response = cleaned_response[7:]
            if cleaned_response.startswith("```"):
                cleaned_response = cleaned_response[3:]
            if cleaned_response.endswith("```"):
                cleaned_response = cleaned_response[:-3]
            cleaned_response = cleaned_response.strip()
            
            # Parse JSON with Pydantic
            parsed = LLMResponse.model_validate_json(cleaned_response)
            
            # Extract line numbers and validate
            if parsed.line_numbers:
                # Ensure line numbers are within bounds
                valid_indices = [i for i in parsed.line_numbers if 0 <= i < len(chunk)]
                
                if not valid_indices:
                    raise ValueError("No valid line numbers in response")
                
                # Limit to max_subtitle_lines
                valid_indices = valid_indices[:self._max_lines]
                
                selected_lines = [chunk[i] for i in valid_indices]
            
            # Extract score and reasoning
            score = parsed.score
            reasoning = parsed.reason
            
            # Validate we got something
            if not selected_lines:
                raise ValueError("No valid line numbers in response")
            
            if not reasoning or len(reasoning.strip()) < 5:
                raise ValueError("Reasoning is too short")
                
        except (ValidationError, json.JSONDecodeError, ValueError) as e:
            self._announcer.announce_error(
                f"Failed to parse JSON response with Pydantic: {type(e).__name__}",
                exception=e
            )
            logger.debug(f"Raw response: {response}")
            # Fallback: select first few lines
            selected_lines = chunk[:min(self._max_lines, len(chunk))]
            reasoning = f"Fallback selection (parsing error: {type(e).__name__})"
        
        return selected_lines, reasoning, score
    
    def _select_top_candidates(
        self, 
        candidates: list[ChunkCandidate], 
        count: int
    ) -> list[ChunkCandidate]:
        """
        Select the top N candidates from all chunks.
        
        Args:
            candidates: List of candidates from different chunks
            count: Number of top candidates to select
            
        Returns:
            List of top candidates sorted by score (descending)
        """
        if not candidates:
            self._announcer.announce_warning("No candidates to select from")
            return []
        
        # Sort by score descending
        sorted_candidates = sorted(candidates, key=lambda c: c.score, reverse=True)
        
        # Log score distribution
        if sorted_candidates:
            scores = [c.score for c in sorted_candidates]
            logger.info(f"Candidate scores: min={min(scores):.2f}, max={max(scores):.2f}, avg={sum(scores)/len(scores):.2f}")
        
        # Return top N
        selected = sorted_candidates[:count]
        logger.info(f"Selected {len(selected)} candidates from {len(candidates)} total (requested {count})")
        
        return selected


# ============================================================================
# INFRASTRUCTURE - DEEPSEEK CLIENT
# ============================================================================

class DeepSeekClient:
    """
    Implementation of ILLMClient for DeepSeek API.
    
    Follows SRP: Only responsible for DeepSeek API communication.
    Follows OCP: Other LLM providers can be added without modifying this.
    """
    
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.deepseek.com/v1",
        model: str = "deepseek-chat",
        timeout: int = 60
    ):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
    
    def generate_completion(self, prompt: str, system_prompt: str | None = None) -> str:
        """
        Generate a completion using DeepSeek API with retry logic.
        
        Args:
            prompt: User prompt
            system_prompt: Optional system prompt for context
            
        Returns:
            Generated text response (JSON string)
        """
        url = f"{self._base_url}/chat/completions"
        
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 300,  # Reduced for shorter responses
            "response_format": {"type": "json_object"}  # Force JSON response
        }
        
        max_retries = 3
        retry_count = 0
        base_delay = 1
        
        while retry_count < max_retries:
            try:
                logger.debug(f"Sending request to DeepSeek API (attempt {retry_count + 1}/{max_retries}): {url}")
                response = requests.post(url, json=payload, headers=headers, timeout=self._timeout)
                response.raise_for_status()
                
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                
                if not content or len(content.strip()) == 0:
                    raise ValueError("Empty response from API")
                
                return content
                
            except (requests.RequestException, KeyError, ValueError) as e:
                retry_count += 1
                logger.warning(f"DeepSeek API request failed (attempt {retry_count}/{max_retries}): {e}")
                
                if retry_count >= max_retries:
                    logger.error(f"Failed to get response from DeepSeek API after {max_retries} attempts")
                    raise
                
                # Exponential backoff
                delay = base_delay * (2 ** (retry_count - 1))
                logger.debug(f"Waiting {delay} seconds before retry...")
                time.sleep(delay)
        
        raise RuntimeError("Failed to get response from DeepSeek API")


# ============================================================================
# INFRASTRUCTURE - JSON CACHE
# ============================================================================

class JSONDialogueCache:
    """
    JSON file-based implementation of IDialogueCache.
    
    Follows SRP: Only responsible for cache persistence.
    Follows OCP: Other cache implementations can be added.
    
    Uses a stable hash of subtitle indices to identify unique dialogues.
    """
    
    def __init__(self, cache_dir: str | Path):
        """
        Initialize JSON cache.
        
        Args:
            cache_dir: Directory to store cache files
        """
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"Initialized dialogue cache at: {self._cache_dir}")
    
    def _get_cache_file(self, movie_id: str) -> Path:
        """Get cache file path for a movie."""
        # Sanitize movie_id for filename
        safe_id = str(movie_id).replace("/", "_").replace("\\", "_")
        return self._cache_dir / f"dialogue_cache_{safe_id}.json"
    
    def _compute_dialogue_hash(self, subtitle_indices: list[int]) -> str:
        """
        Compute a stable hash for a dialogue based on subtitle indices.
        
        Args:
            subtitle_indices: List of subtitle indices
            
        Returns:
            Hash string
        """
        # Sort indices to ensure consistent hash regardless of order
        sorted_indices = sorted(subtitle_indices)
        indices_str = "_".join(str(i) for i in sorted_indices)
        return hashlib.sha256(indices_str.encode()).hexdigest()[:16]
    
    def get_cached_dialogues(self, movie_id: str) -> list[CachedDialogue]:
        """
        Retrieve cached dialogues for a movie.
        
        Args:
            movie_id: Movie identifier
            
        Returns:
            List of cached dialogues, empty if not found
        """
        cache_file = self._get_cache_file(movie_id)
        
        if not cache_file.exists():
            logger.debug(f"No cache file found for movie {movie_id}")
            return []
        
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            
            dialogues = []
            for item in data:
                dialogues.append(CachedDialogue(
                    movie_id=item["movie_id"],
                    movie_title=item["movie_title"],
                    subtitle_indices=item["subtitle_indices"],
                    reasoning=item["reasoning"],
                    score=item["score"]
                ))
            
            logger.info(f"Loaded {len(dialogues)} cached dialogues for movie {movie_id}")
            return dialogues
        except Exception as e:
            logger.error(f"Failed to load cache for movie {movie_id}: {e}")
            return []
    
    def save_dialogues(self, movie_id: str, dialogues: list[CachedDialogue]) -> None:
        """
        Save dialogues to cache, avoiding duplicates based on subtitle indices.
        
        Args:
            movie_id: Movie identifier
            dialogues: List of dialogues to cache
        """
        cache_file = self._get_cache_file(movie_id)
        
        try:
            # Load existing cache if it exists
            existing_data = []
            if cache_file.exists():
                try:
                    with open(cache_file, "r", encoding="utf-8") as f:
                        existing_data = json.load(f)
                except Exception as e:
                    logger.warning(f"Failed to load existing cache, will overwrite: {e}")
            
            # Build a set of existing dialogue hashes
            existing_hashes = set()
            for item in existing_data:
                dialogue_hash = self._compute_dialogue_hash(item["subtitle_indices"])
                existing_hashes.add(dialogue_hash)
            
            # Add new dialogues, avoiding duplicates
            data = existing_data.copy()
            new_count = 0
            
            for dialogue in dialogues:
                dialogue_hash = self._compute_dialogue_hash(dialogue.subtitle_indices)
                
                if dialogue_hash not in existing_hashes:
                    data.append({
                        "movie_id": dialogue.movie_id,
                        "movie_title": dialogue.movie_title,
                        "subtitle_indices": dialogue.subtitle_indices,
                        "reasoning": dialogue.reasoning,
                        "score": dialogue.score
                    })
                    existing_hashes.add(dialogue_hash)
                    new_count += 1
                else:
                    logger.debug(f"Skipping duplicate dialogue with hash {dialogue_hash}")
            
            # Write to file
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            
            logger.info(f"Saved {new_count} new dialogues to cache (total: {len(data)}): {cache_file}")
        except Exception as e:
            logger.error(f"Failed to save cache for movie {movie_id}: {e}")
            raise
    
    def clear_cache(self, movie_id: str | None = None) -> None:
        """
        Clear cache for a specific movie or all movies.
        
        Args:
            movie_id: Movie identifier, or None to clear all
        """
        if movie_id:
            cache_file = self._get_cache_file(movie_id)
            if cache_file.exists():
                cache_file.unlink()
                logger.info(f"Cleared cache for movie {movie_id}")
        else:
            # Clear all cache files
            count = 0
            for cache_file in self._cache_dir.glob("dialogue_cache_*.json"):
                cache_file.unlink()
                count += 1
            logger.info(f"Cleared {count} dialogue cache files")


# ============================================================================
# INFRASTRUCTURE - LOGGING ANNOUNCER
# ============================================================================

class LoggingAnnouncer:
    """
    Implementation of IAnnouncer that uses Python logging.
    
    Follows SRP: Only responsible for announcing messages via logging.
    """
    
    def __init__(self, logger_name: str = __name__):
        """
        Initialize logging announcer.
        
        Args:
            logger_name: Name of the logger to use
        """
        self._logger = logging.getLogger(logger_name)
    
    def announce_error(self, message: str, exception: Exception | None = None) -> None:
        """Announce an error that occurred during processing."""
        if exception:
            self._logger.error(f"{message}: {exception}", exc_info=True)
        else:
            self._logger.error(message)
    
    def announce_warning(self, message: str) -> None:
        """Announce a warning during processing."""
        self._logger.warning(message)
    
    def announce_info(self, message: str) -> None:
        """Announce informational message."""
        self._logger.info(message)


# ============================================================================
# FACTORY / HELPER FUNCTIONS
# ============================================================================

def create_dialogue_request_service(
    deepseek_api_key: str,
    kinobot_base_url: str,
    kinobot_api_key: str,
    content_provider_factory: IContentProviderFactory,
    content_api_key: str,
    announcer: IAnnouncer | None = None,
    cache_dir: str | Path | None = None,
    max_subtitle_lines: int = 5,
    chunk_size: int = 150,
    selections_per_movie: int = 7,
    trending_limit: int = 10
) -> CreateDialogueRequest:
    """
    Factory function to create a fully configured CreateDialogueRequest use case.
    
    Args:
        deepseek_api_key: API key for DeepSeek
        kinobot_base_url: Base URL for Kinobot API
        kinobot_api_key: API key for Kinobot
        content_provider_factory: Factory for creating content providers (TMDB, IMDB, etc.)
        content_api_key: API key for the content provider
        announcer: Announcer for error/warning messages (optional, defaults to LoggingAnnouncer)
        cache_dir: Directory for cache files (optional)
        max_subtitle_lines: Maximum subtitle lines to select (default: 5 for short quotes)
        chunk_size: Number of subtitles per chunk (default: 150)
        selections_per_movie: Number of dialogue selections per movie (default: 7)
        trending_limit: Number of trending movies to fetch (default: 10)
        
    Returns:
        Configured CreateDialogueRequest instance
    """
    from .rest_client import KinobotAPIClientFactory
    
    llm_client = DeepSeekClient(api_key=deepseek_api_key)
    subtitle_provider = KinobotAPIClientFactory.create(
        base_url=kinobot_base_url,
        api_key=kinobot_api_key
    )
    
    # Create announcer if not provided
    if announcer is None:
        announcer = LoggingAnnouncer()
    
    # Create cache if directory provided
    cache = None
    if cache_dir:
        cache = JSONDialogueCache(cache_dir=cache_dir)
    
    # Create content provider using factory
    content_provider = content_provider_factory.create(api_key=content_api_key)
    
    # Create trending content use case with limit
    content_repository = InMemoryContentRepository()
    trending_content = GatherTrendingContent(
        provider=content_provider,
        repository=content_repository,
        trending_limit=trending_limit
    )
    
    return CreateDialogueRequest(
        llm_client=llm_client,
        subtitle_provider=subtitle_provider,
        announcer=announcer,
        trending_content=trending_content,
        cache=cache,
        max_subtitle_lines=max_subtitle_lines,
        chunk_size=chunk_size,
        selections_per_movie=selections_per_movie
    )
