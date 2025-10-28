"""
HTTP client for Kinobot REST API.

Follows SOLID principles:
- SRP: Focused only on API communication
- OCP: Extensible via the protocol interface
- DIP: Depends on HTTPClient protocol abstraction
"""

import logging
from typing import List, Protocol
from urllib.parse import urljoin, urlencode

import requests
from pydantic import BaseModel, ConfigDict

from typing import Union, Optional

logger = logging.getLogger(__name__)


class MediaItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Union[str, int]
    pretty_title: str
    simple_title: str
    parallel_title: str
    sub_title: Optional[str] = None
    backdrop: Optional[str] = None
    type: str
    keywords: List[str] = []


class Subtitle(BaseModel):
    index: int
    content: str
    start_timestamp: int = 0
    end_timestamp: int = 0
    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_srt_subtitle(cls, srt_subtitle):
        """Convert an srt.Subtitle object to a Pydantic Subtitle model.

        :param srt_subtitle: srt.Subtitle object
        :return: Subtitle pydantic model
        """
        return cls(
            index=srt_subtitle.index,
            content=srt_subtitle.content,
            start_timestamp=int(srt_subtitle.start.total_seconds() * 1000),
            end_timestamp=int(srt_subtitle.end.total_seconds() * 1000),
        )


class Bracket(BaseModel):
    index: Optional[int] = None
    subtitle_quote: Optional[str] = None
    subtitle_timestamp: Optional[int] = None
    timestamp: Optional[int] = None
    raw: str
    type: str


class RequestData(BaseModel):
    type: str
    comment: str
    model_config = ConfigDict(from_attributes=True)


class FinishedRequest(BaseModel):
    media_items: List[MediaItem]
    request_data: RequestData
    image_uris: List[str]
    model_config = ConfigDict(from_attributes=True)


class HTTPClient(Protocol):
    """Protocol for HTTP client dependency."""

    def get(self, url: str, params: dict) -> dict:
        """Execute GET request and return JSON response."""
        ...

    def post(self, url: str, params: dict, json: dict) -> dict: ...


class RequestsHTTPClient:
    """Concrete implementation using requests library."""

    def __init__(self, timeout: int = 30):
        self._timeout = timeout
        self._session = requests.Session()

    def get(self, url: str, params: dict) -> dict:
        response = self._session.get(url, params=params, timeout=self._timeout)
        response.raise_for_status()
        return response.json()

    def post(self, url: str, params: dict, json: dict) -> dict:
        response = self._session.post(
            url, params=params, json=json, timeout=self._timeout
        )
        response.raise_for_status()
        return response.json()


class KinobotAPIClient:
    """
    Client for Kinobot REST API.

    Depends on HTTPClient abstraction for actual HTTP communication.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        http_client: HTTPClient,
    ):
        """
        Initialize API client.

        Args:
            base_url: Base URL of the API (e.g., "http://127.0.0.1:16047")
            api_key: API key for authentication
            http_client: HTTP client implementation
        """
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._http_client = http_client

    def _build_url(self, endpoint: str) -> str:
        """Build full URL for an endpoint."""
        return urljoin(self._base_url + "/", endpoint.lstrip("/"))

    def _add_api_key(self, params: dict) -> dict:
        """Add API key to request parameters."""
        return {**params, "api_key": self._api_key}

    def process_request(self, content: str) -> FinishedRequest:
        """
        Process a request and get finished result with images.

        Args:
            content: Request content string

        Returns:
            FinishedRequest with media items, request data, and image URIs
        """
        url = self._build_url("/request")
        params = self._add_api_key({"content": content})

        logger.debug("Processing request with content: %s", content)
        response_data = self._http_client.get(url, params)

        return FinishedRequest(**response_data)

    def create_request(
        self,
        request_id: str,
        user_id: str,
        content: str,
        username: str = "mr kino",
    ) -> dict:
        """
        Create a new request.

        Args:
            request_id: Unique ID for the request
            user_id: ID of the user creating the request
            content: Request content string
            username: Username of the requester (default: "mr kino")

        Returns:
            Response dict with status and id
        """
        url = self._build_url("/request/create")
        params = self._add_api_key({})
        payload = {
            "id": request_id,
            "user_id": user_id,
            "content": content,
            "username": username,
        }

        logger.debug("Creating request with id: %s, user_id: %s", request_id, user_id)
        response_data = self._http_client.post(url, params, payload)

        return response_data

    def verify_request(self, request_id: str) -> dict:
        """
        Verify a request by ID.

        Args:
            request_id: ID of the request to verify

        Returns:
            Response dict with status and id
        """
        url = self._build_url("/request/verify")
        params = self._add_api_key({})
        payload = {"id": request_id}

        logger.debug("Verifying request with id: %s", request_id)
        response_data = self._http_client.post(url, params, payload)

        return response_data

    def search_media(self, query: str) -> List[MediaItem]:
        """
        Search for media items.

        Args:
            query: Search query string

        Returns:
            List of matching MediaItem objects
        """
        url = self._build_url("/mediasearch")
        params = self._add_api_key({"query": query})

        logger.debug("Searching media with query: %s", query)
        response_data = self._http_client.get(url, params)

        return [MediaItem(**item) for item in response_data]

    def search_brackets(self, media_id: int, query: str) -> List[Bracket]:
        """
        Search for subtitle brackets in a media item.

        Args:
            media_id: ID of the media item
            query: Search query for subtitles

        Returns:
            List of matching Bracket objects
        """
        url = self._build_url("/bracket")
        params = self._add_api_key({"id": media_id, "query": query})

        logger.debug("Searching brackets for media %s with query: %s", media_id, query)
        print(url)
        response_data = self._http_client.get(url, params)

        return [Bracket(**bracket) for bracket in response_data]

    def get_subtitles(self, media_id: str) -> List[Subtitle]:
        """
        Get all subtitles for a media item.

        Args:
            media_id: ID of the media item

        Returns:
            List of Subtitle objects
        """
        url = self._build_url("/subtitles")
        params = self._add_api_key({"id": media_id})

        logger.debug("Getting subtitles for media: %s", media_id)
        response_data = self._http_client.get(url, params)

        return [Subtitle(**subtitle) for subtitle in response_data]


class KinobotAPIClientFactory:
    """Factory for creating KinobotAPIClient instances."""

    @staticmethod
    def create(
        base_url: str,
        api_key: str,
        timeout: int = 30,
    ) -> KinobotAPIClient:
        """
        Create a KinobotAPIClient with default dependencies.

        Args:
            base_url: Base URL of the API
            api_key: API key for authentication
            timeout: HTTP request timeout in seconds

        Returns:
            Configured KinobotAPIClient instance
        """
        http_client = RequestsHTTPClient(timeout=timeout)
        return KinobotAPIClient(
            base_url=base_url,
            api_key=api_key,
            http_client=http_client,
        )
