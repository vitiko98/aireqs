"""
Service for gathering trending movies and TV shows from external providers.

Architecture:
- Domain models: Movie, TVShow
- Protocols: IContentProvider, IContentProviderFactory, IContentRepository
- Use case: GatherTrendingContent
- Infrastructure: TMDBContentProvider, TMDBContentProviderFactory, InMemoryContentRepository
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol, Literal
import requests
import logging


logger = logging.getLogger(__name__)


# ============================================================================
# DOMAIN MODELS
# ============================================================================

@dataclass
class Movie:
    """Represents a movie with trending information."""
    id: str
    title: str
    release_date: date | None
    popularity: float
    vote_average: float
    poster_path: str | None = None


@dataclass
class TVShow:
    """Represents a TV show with trending information."""
    id: str
    name: str
    first_air_date: date | None
    popularity: float
    vote_average: float
    poster_path: str | None = None


# ============================================================================
# PROTOCOLS (INTERFACES)
# ============================================================================

TimeWindow = Literal["day", "week"]


class IContentProvider(Protocol):
    """Interface for fetching trending content from external sources."""
    
    def get_trending_movies(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[Movie]:
        """Fetch trending movies for the specified time window."""
        ...
    
    def get_trending_tv_shows(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[TVShow]:
        """Fetch trending TV shows for the specified time window."""
        ...
    
    def get_popular_movies(self, min_release_date: date | None = None, limit: int | None = None) -> list[Movie]:
        """Fetch popular movies, optionally filtered by minimum release date."""
        ...
    
    def get_popular_tv_shows(self, min_first_air_date: date | None = None, limit: int | None = None) -> list[TVShow]:
        """Fetch popular TV shows, optionally filtered by minimum first air date."""
        ...


class IContentProviderFactory(Protocol):
    """Interface for creating content provider instances."""
    
    def create(self, api_key: str) -> IContentProvider:
        """
        Create a content provider instance.
        
        Args:
            api_key: API key for the content provider service
            
        Returns:
            Configured content provider
        """
        ...


class IContentRepository(Protocol):
    """Interface for storing and retrieving content."""
    
    def save_movies(self, movies: list[Movie]) -> None:
        """Persist movies to storage."""
        ...
    
    def save_tv_shows(self, shows: list[TVShow]) -> None:
        """Persist TV shows to storage."""
        ...
    
    def get_all_movies(self) -> list[Movie]:
        """Retrieve all stored movies."""
        ...
    
    def get_all_tv_shows(self) -> list[TVShow]:
        """Retrieve all stored TV shows."""
        ...


# ============================================================================
# USE CASE
# ============================================================================

@dataclass
class TrendingContentResult:
    """Result of gathering trending content."""
    trending_movies_count: int
    trending_tv_shows_count: int
    popular_movies_count: int
    popular_tv_shows_count: int
    trending_movies: list[Movie]
    trending_tv_shows: list[TVShow]
    popular_movies: list[Movie]
    popular_tv_shows: list[TVShow]


class GatherTrendingContent:
    """
    Use case for gathering trending and popular movies and TV shows.
    
    Follows SRP: Only orchestrates the gathering process.
    Follows DIP: Depends on abstractions (protocols), not concrete implementations.
    """
    
    def __init__(
        self,
        provider: IContentProvider,
        repository: IContentRepository,
        trending_limit: int = 10
    ):
        self._provider = provider
        self._repository = repository
        self._trending_limit = trending_limit
    
    def execute(
        self, 
        time_window: TimeWindow = "week",
        include_popular_from_last_year: bool = True
    ) -> TrendingContentResult:
        """
        Gather trending and popular content and store it.
        
        Args:
            time_window: Time period for trending content ("day" or "week")
            include_popular_from_last_year: Whether to include popular content from the last year
            
        Returns:
            TrendingContentResult with counts and content lists
        """
        # Gather trending content with limit
        trending_movies = self._provider.get_trending_movies(time_window, limit=self._trending_limit)
        trending_shows = self._provider.get_trending_tv_shows(time_window, limit=self._trending_limit)
        
        # Gather popular content from last year if requested
        popular_movies = []
        popular_shows = []
        
        if include_popular_from_last_year:
            one_year_ago = date.today() - timedelta(days=365)
            popular_movies = self._provider.get_popular_movies(min_release_date=one_year_ago)
            popular_shows = self._provider.get_popular_tv_shows(min_first_air_date=one_year_ago)
        
        # Combine all content for storage
        all_movies = trending_movies + popular_movies
        all_shows = trending_shows + popular_shows
        
        # Remove duplicates by ID while preserving order
        unique_movies = self._deduplicate_movies(all_movies)
        unique_shows = self._deduplicate_shows(all_shows)
        
        self._repository.save_movies(unique_movies)
        self._repository.save_tv_shows(unique_shows)
        
        return TrendingContentResult(
            trending_movies_count=len(trending_movies),
            trending_tv_shows_count=len(trending_shows),
            popular_movies_count=len(popular_movies),
            popular_tv_shows_count=len(popular_shows),
            trending_movies=trending_movies,
            trending_tv_shows=trending_shows,
            popular_movies=popular_movies,
            popular_tv_shows=popular_shows
        )
    
    def _deduplicate_movies(self, movies: list[Movie]) -> list[Movie]:
        """Remove duplicate movies by ID, keeping first occurrence."""
        seen_ids = set()
        unique = []
        for movie in movies:
            if movie.id not in seen_ids:
                seen_ids.add(movie.id)
                unique.append(movie)
        return unique
    
    def _deduplicate_shows(self, shows: list[TVShow]) -> list[TVShow]:
        """Remove duplicate TV shows by ID, keeping first occurrence."""
        seen_ids = set()
        unique = []
        for show in shows:
            if show.id not in seen_ids:
                seen_ids.add(show.id)
                unique.append(show)
        return unique


# ============================================================================
# INFRASTRUCTURE - TMDB PROVIDER
# ============================================================================

class TMDBContentProvider:
    """
    Implementation of IContentProvider for The Movie Database (TMDB) API.
    
    Follows SRP: Only responsible for fetching data from TMDB.
    Follows OCP: New providers can be added without modifying this class.
    """
    
    def __init__(self, api_key: str, base_url: str = "https://api.themoviedb.org/3"):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
    
    def get_trending_movies(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[Movie]:
        """Fetch trending movies from TMDB API."""
        url = f"{self._base_url}/trending/movie/{time_window}"
        params = {"api_key": self._api_key}
        
        response = requests.get(url, params=params)
        response.raise_for_status()
        
        data = response.json()
        movies = [self._parse_movie(item) for item in data.get("results", [])]
        
        # Apply limit if specified
        if limit is not None:
            movies = movies[:limit]
        
        return movies
    
    def get_trending_tv_shows(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[TVShow]:
        """Fetch trending TV shows from TMDB API."""
        url = f"{self._base_url}/trending/tv/{time_window}"
        params = {"api_key": self._api_key}
        
        response = requests.get(url, params=params)
        response.raise_for_status()
        
        data = response.json()
        shows = [self._parse_tv_show(item) for item in data.get("results", [])]
        
        # Apply limit if specified
        if limit is not None:
            shows = shows[:limit]
        
        return shows
    
    def get_popular_movies(self, min_release_date: date | None = None, limit: int | None = None) -> list[Movie]:
        """
        Fetch popular movies from TMDB API.
        
        Args:
            min_release_date: Optional minimum release date to filter movies
            limit: Optional maximum number of movies to return
            
        Returns:
            List of popular movies, filtered by release date if specified
        """
        url = f"{self._base_url}/movie/popular"
        params = {"api_key": self._api_key}
        
        all_movies = []
        
        # Fetch multiple pages to get more results
        for page in range(1, 6):  # Fetch 5 pages (up to 100 movies)
            params["page"] = page
            response = requests.get(url, params=params)
            response.raise_for_status()
            
            data = response.json()
            movies = [self._parse_movie(item) for item in data.get("results", [])]
            all_movies.extend(movies)
            
            # Stop if we've reached the limit
            if limit is not None and len(all_movies) >= limit:
                all_movies = all_movies[:limit]
                break
            
            # Stop if we've reached the last page
            if page >= data.get("total_pages", 0):
                break
        
        # Filter by release date if specified
        if min_release_date:
            all_movies = [
                movie for movie in all_movies
                if movie.release_date and movie.release_date >= min_release_date
            ]
        
        # Apply limit after filtering if specified
        if limit is not None:
            all_movies = all_movies[:limit]
        
        return all_movies
    
    def get_popular_tv_shows(self, min_first_air_date: date | None = None, limit: int | None = None) -> list[TVShow]:
        """
        Fetch popular TV shows from TMDB API.
        
        Args:
            min_first_air_date: Optional minimum first air date to filter shows
            limit: Optional maximum number of shows to return
            
        Returns:
            List of popular TV shows, filtered by first air date if specified
        """
        url = f"{self._base_url}/tv/popular"
        params = {"api_key": self._api_key}
        
        all_shows = []
        
        # Fetch multiple pages to get more results
        for page in range(1, 6):  # Fetch 5 pages (up to 100 shows)
            params["page"] = page
            response = requests.get(url, params=params)
            response.raise_for_status()
            
            data = response.json()
            shows = [self._parse_tv_show(item) for item in data.get("results", [])]
            all_shows.extend(shows)
            
            # Stop if we've reached the limit
            if limit is not None and len(all_shows) >= limit:
                all_shows = all_shows[:limit]
                break
            
            # Stop if we've reached the last page
            if page >= data.get("total_pages", 0):
                break
        
        # Filter by first air date if specified
        if min_first_air_date:
            all_shows = [
                show for show in all_shows
                if show.first_air_date and show.first_air_date >= min_first_air_date
            ]
        
        # Apply limit after filtering if specified
        if limit is not None:
            all_shows = all_shows[:limit]
        
        return all_shows
    
    def _parse_movie(self, data: dict) -> Movie:
        """Parse TMDB movie data into domain model."""
        release_date = None
        if data.get("release_date"):
            try:
                release_date = date.fromisoformat(data["release_date"])
            except ValueError:
                pass
        
        return Movie(
            id=str(data["id"]),
            title=data.get("title", "Unknown"),
            release_date=release_date,
            popularity=float(data.get("popularity", 0.0)),
            vote_average=float(data.get("vote_average", 0.0)),
            poster_path=data.get("poster_path")
        )
    
    def _parse_tv_show(self, data: dict) -> TVShow:
        """Parse TMDB TV show data into domain model."""
        first_air_date = None
        if data.get("first_air_date"):
            try:
                first_air_date = date.fromisoformat(data["first_air_date"])
            except ValueError:
                pass
        
        return TVShow(
            id=str(data["id"]),
            name=data.get("name", "Unknown"),
            first_air_date=first_air_date,
            popularity=float(data.get("popularity", 0.0)),
            vote_average=float(data.get("vote_average", 0.0)),
            poster_path=data.get("poster_path")
        )


# ============================================================================
# INFRASTRUCTURE - TMDB FACTORY
# ============================================================================

class TMDBContentProviderFactory:
    """
    Factory for creating TMDBContentProvider instances.
    
    Follows SRP: Only responsible for creating TMDB providers.
    Follows OCP: Other factories can be added for different providers (IMDB, Trakt, etc.)
    """
    
    def __init__(self, base_url: str = "https://api.themoviedb.org/3"):
        """
        Initialize factory.
        
        Args:
            base_url: Base URL for TMDB API (allows testing with mock servers)
        """
        self._base_url = base_url
    
    def create(self, api_key: str) -> IContentProvider:
        """
        Create a TMDBContentProvider instance.
        
        Args:
            api_key: TMDB API key
            
        Returns:
            Configured TMDBContentProvider
        """
        return TMDBContentProvider(api_key=api_key, base_url=self._base_url)


# ============================================================================
# INFRASTRUCTURE - RADARR PROVIDER
# ============================================================================

class RadarrContentProvider:
    """
    Implementation of IContentProvider for Radarr API.
    
    Follows SRP: Only responsible for fetching data from Radarr.
    Follows OCP: New provider added without modifying existing code.
    
    Returns random movies from random years in your Radarr library.
    """
    
    def __init__(self, api_key: str, base_url: str, year_range: tuple[int, int] = (2000, 2024)):
        """
        Initialize Radarr provider.
        
        Args:
            api_key: Radarr API key
            base_url: Base URL for Radarr instance (e.g., "http://localhost:7878")
            year_range: Tuple of (min_year, max_year) for random year selection
        """
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._year_range = year_range
    
    def get_trending_movies(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[Movie]:
        """
        Get random movies from a random year in Radarr library.
        
        Since Radarr doesn't have "trending", we return random movies from a random year.
        """
        import random
        
        random_year = random.randint(self._year_range[0], self._year_range[1])
        logger.info(f"Radarr: Fetching movies from random year {random_year}")
        
        url = f"{self._base_url}/api/v3/movie"
        headers = {"X-Api-Key": self._api_key}
        
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        
        data = response.json()
        
        year_movies = []
        skipped_no_tmdb_id = 0
        
        for item in data:
            movie = self._parse_radarr_movie(item)
            
            # Skip movies without valid TMDB ID
            if movie.id == "invalid":
                skipped_no_tmdb_id += 1
                continue
            
            if movie.release_date and movie.release_date.year == random_year:
                year_movies.append(movie)
        
        if skipped_no_tmdb_id > 0:
            logger.info(f"Radarr: Skipped {skipped_no_tmdb_id} movies without TMDB ID")
        
        random.shuffle(year_movies)
        
        if limit is not None:
            year_movies = year_movies[:limit]
        
        logger.info(f"Radarr: Found {len(year_movies)} movies from {random_year}")
        return year_movies
    
    def get_trending_tv_shows(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[TVShow]:
        """Radarr only handles movies, not TV shows."""
        return []
    
    def get_popular_movies(self, min_release_date: date | None = None, limit: int | None = None) -> list[Movie]:
        """
        Get random movies from Radarr library.
        
        Returns movies from a random year, optionally filtered by min_release_date.
        """
        import random
        
        random_year = random.randint(self._year_range[0], self._year_range[1])
        logger.info(f"Radarr: Fetching popular movies from random year {random_year}")
        
        url = f"{self._base_url}/api/v3/movie"
        headers = {"X-Api-Key": self._api_key}
        
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        
        data = response.json()
        
        filtered_movies = []
        skipped_no_tmdb_id = 0
        
        for item in data:
            movie = self._parse_radarr_movie(item)
            
            # Skip movies without valid TMDB ID
            if movie.id == "invalid":
                skipped_no_tmdb_id += 1
                continue
            
            if not movie.release_date:
                continue
            
            if movie.release_date.year != random_year:
                continue
            
            if min_release_date and movie.release_date < min_release_date:
                continue
            
            filtered_movies.append(movie)
        
        if skipped_no_tmdb_id > 0:
            logger.info(f"Radarr: Skipped {skipped_no_tmdb_id} movies without TMDB ID")
        
        random.shuffle(filtered_movies)
        
        if limit is not None:
            filtered_movies = filtered_movies[:limit]
        
        logger.info(f"Radarr: Found {len(filtered_movies)} movies from {random_year}")
        return filtered_movies
    
    def get_popular_tv_shows(self, min_first_air_date: date | None = None, limit: int | None = None) -> list[TVShow]:
        """Radarr only handles movies, not TV shows."""
        return []
    
    def _parse_radarr_movie(self, data: dict) -> Movie:
        """Parse Radarr movie data into domain model."""
        release_date = None
        
        # Try different date fields Radarr might use
        date_str = data.get("digitalRelease") or data.get("physicalRelease") or data.get("inCinemas")
        
        if date_str:
            try:
                # Radarr uses ISO format with time
                release_date = datetime.fromisoformat(date_str.replace("Z", "+00:00")).date()
            except (ValueError, AttributeError):
                pass
        
        # Use tmdbId, NOT the Radarr internal id
        # This is critical because the rest of the system uses TMDB IDs
        movie_id = str(data.get("tmdbId", ""))
        
        # Skip movies without TMDB ID
        if not movie_id or movie_id == "None" or movie_id == "0" or movie_id == "":
            # Return a movie with invalid ID that will be filtered out
            return Movie(
                id="invalid",
                title=data.get("title", "Unknown"),
                release_date=release_date,
                popularity=0.0,
                vote_average=0.0,
                poster_path=None
            )
        
        # Get ratings
        ratings = data.get("ratings", {})
        vote_average = 0.0
        
        # Try to get rating from various sources
        if "imdb" in ratings:
            vote_average = float(ratings["imdb"].get("value", 0.0))
        elif "tmdb" in ratings:
            vote_average = float(ratings["tmdb"].get("value", 0.0))
        elif "rottenTomatoes" in ratings:
            # Convert percentage to 0-10 scale
            vote_average = float(ratings["rottenTomatoes"].get("value", 0.0)) / 10.0
        
        # Get poster path
        poster_path = None
        images = data.get("images", [])
        for image in images:
            if image.get("coverType") == "poster":
                poster_path = image.get("remoteUrl")
                break
        
        # Calculate popularity based on available metrics
        popularity = vote_average * 10  # Simple popularity metric
        
        return Movie(
            id=movie_id,
            title=data.get("title", "Unknown"),
            release_date=release_date,
            popularity=popularity,
            vote_average=vote_average,
            poster_path=poster_path
        )


class RadarrContentProviderFactory:
    """
    Factory for creating RadarrContentProvider instances.
    
    Follows SRP: Only responsible for creating Radarr providers.
    """
    
    def __init__(self, base_url: str, year_range: tuple[int, int] = (2000, 2024)):
        """
        Initialize factory.
        
        Args:
            base_url: Base URL for Radarr instance
            year_range: Tuple of (min_year, max_year) for random year selection
        """
        self._base_url = base_url
        self._year_range = year_range
    
    def create(self, api_key: str) -> IContentProvider:
        """
        Create a RadarrContentProvider instance.
        
        Args:
            api_key: Radarr API key
            
        Returns:
            Configured RadarrContentProvider
        """
        return RadarrContentProvider(
            api_key=api_key, 
            base_url=self._base_url,
            year_range=self._year_range
        )


# ============================================================================
# INFRASTRUCTURE - MULTI PROVIDER
# ============================================================================

class MultiContentProvider:
    """
    Content provider that aggregates results from multiple providers.
    
    Follows SRP: Only responsible for coordinating multiple providers.
    Follows DIP: Depends on IContentProvider abstraction.
    """
    
    def __init__(self, providers: list[IContentProvider]):
        """
        Initialize multi-provider.
        
        Args:
            providers: List of content providers to aggregate
        """
        import random
        
        if not providers:
            raise ValueError("At least one provider must be specified")
        
        self._providers = providers
        self._random = random.Random()
    
    def _deduplicate_movies(self, movies: list[Movie]) -> list[Movie]:
        """Remove duplicate movies by ID, keeping first occurrence."""
        seen_ids = set()
        unique = []
        for movie in movies:
            if movie.id not in seen_ids:
                seen_ids.add(movie.id)
                unique.append(movie)
        return unique
    
    def _deduplicate_shows(self, shows: list[TVShow]) -> list[TVShow]:
        """Remove duplicate TV shows by ID, keeping first occurrence."""
        seen_ids = set()
        unique = []
        for show in shows:
            if show.id not in seen_ids:
                seen_ids.add(show.id)
                unique.append(show)
        return unique
    
    def get_trending_movies(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[Movie]:
        """Get trending movies from all providers and shuffle."""
        all_movies = []
        
        for provider in self._providers:
            try:
                movies = provider.get_trending_movies(time_window, limit)
                all_movies.extend(movies)
                logger.info(f"Got {len(movies)} movies from {provider.__class__.__name__}")
            except Exception as e:
                logger.warning(f"Provider {provider.__class__.__name__} failed: {e}")
        
        # Remove duplicates
        all_movies = self._deduplicate_movies(all_movies)
        
        self._random.shuffle(all_movies)
        
        if limit is not None:
            all_movies = all_movies[:limit]
        
        logger.info(f"Returning {len(all_movies)} unique movies after deduplication")
        return all_movies
    
    def get_trending_tv_shows(self, time_window: TimeWindow = "week", limit: int | None = None) -> list[TVShow]:
        """Get trending TV shows from all providers and shuffle."""
        all_shows = []
        
        for provider in self._providers:
            try:
                shows = provider.get_trending_tv_shows(time_window, limit)
                all_shows.extend(shows)
            except Exception as e:
                logger.warning(f"Provider {provider.__class__.__name__} failed: {e}")
        
        # Remove duplicates
        all_shows = self._deduplicate_shows(all_shows)
        
        self._random.shuffle(all_shows)
        
        if limit is not None:
            all_shows = all_shows[:limit]
        
        return all_shows
    
    def get_popular_movies(self, min_release_date: date | None = None, limit: int | None = None) -> list[Movie]:
        """Get popular movies from all providers and shuffle."""
        all_movies = []
        
        for provider in self._providers:
            try:
                movies = provider.get_popular_movies(min_release_date, limit)
                all_movies.extend(movies)
                logger.info(f"Got {len(movies)} movies from {provider.__class__.__name__}")
            except Exception as e:
                logger.warning(f"Provider {provider.__class__.__name__} failed: {e}")
        
        # Remove duplicates
        all_movies = self._deduplicate_movies(all_movies)
        
        self._random.shuffle(all_movies)
        
        if limit is not None:
            all_movies = all_movies[:limit]
        
        logger.info(f"Returning {len(all_movies)} unique movies after deduplication")
        return all_movies
    
    def get_popular_tv_shows(self, min_first_air_date: date | None = None, limit: int | None = None) -> list[TVShow]:
        """Get popular TV shows from all providers and shuffle."""
        all_shows = []
        
        for provider in self._providers:
            try:
                shows = provider.get_popular_tv_shows(min_first_air_date, limit)
                all_shows.extend(shows)
            except Exception as e:
                logger.warning(f"Provider {provider.__class__.__name__} failed: {e}")
        
        # Remove duplicates
        all_shows = self._deduplicate_shows(all_shows)
        
        self._random.shuffle(all_shows)
        
        if limit is not None:
            all_shows = all_shows[:limit]
        
        return all_shows


# ============================================================================
# INFRASTRUCTURE - IN-MEMORY REPOSITORY
# ============================================================================

class InMemoryContentRepository:
    """
    Simple in-memory implementation of IContentRepository.
    
    Follows SRP: Only responsible for storing/retrieving content.
    Can be easily replaced with database implementation.
    """
    
    def __init__(self):
        self._movies: list[Movie] = []
        self._tv_shows: list[TVShow] = []
    
    def save_movies(self, movies: list[Movie]) -> None:
        """Store movies, replacing existing ones."""
        self._movies = movies.copy()
    
    def save_tv_shows(self, shows: list[TVShow]) -> None:
        """Store TV shows, replacing existing ones."""
        self._tv_shows = shows.copy()
    
    def get_all_movies(self) -> list[Movie]:
        """Retrieve all stored movies."""
        return self._movies.copy()
    
    def get_all_tv_shows(self) -> list[TVShow]:
        """Retrieve all stored TV shows."""
        return self._tv_shows.copy()
