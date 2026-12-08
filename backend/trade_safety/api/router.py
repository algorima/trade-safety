"""
Trade Safety Router for K-pop Merchandise Trading Safety Checks.

This module provides public API endpoints for trade safety analysis:
- POST /trade-safety: Create a new safety check (returns full analysis)
- GET /trade-safety/{check_id}: Get detailed results (public access with check_id)
"""

import logging

from aioia_core.auth import UserInfoProvider
from aioia_core.errors import RESOURCE_NOT_FOUND, VALIDATION_ERROR, ErrorResponse
from aioia_core.fastapi import BaseCrudRouter
from aioia_core.settings import JWTSettings, OpenAIAPISettings
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import sessionmaker

from trade_safety.factories import TradeSafetyCheckManagerFactory
from trade_safety.preview_service import PreviewService
from trade_safety.repositories.trade_safety_repository import (
    DatabaseTradeSafetyCheckManager,
)
from trade_safety.schemas import (
    PostPreview,
    TradeSafetyCheck,
    TradeSafetyCheckCreate,
    TradeSafetyCheckUpdate,
)
from trade_safety.service import TradeSafetyService
from trade_safety.settings import TradeSafetyModelSettings

logger = logging.getLogger(__name__)


# ==============================================================================
# API Request/Response Schemas (Router-level, not in domain models)
# ==============================================================================


class TradeSafetyCheckRequest(BaseModel):
    """Public API request for creating a trade safety check
    with optional output language selection for analysis results."""

    input_text: str = Field(description="Trade post URL or text")
    output_language: str = Field(
        default="en", description="Output language for analysis results"
    )


class PreviewRequest(BaseModel):
    """Request schema for post preview endpoint"""

    url: str = Field(description="Social media post URL (Twitter/X)")


class PreviewResponse(BaseModel):
    """Response schema for post preview endpoint"""

    data: PostPreview


class SingleItemResponseModel(BaseModel):
    """Standard CRUD response wrapping single item in data field"""

    data: TradeSafetyCheck


# ==============================================================================
# Router Implementation
# ==============================================================================


class TradeSafetyRouter(
    BaseCrudRouter[
        TradeSafetyCheck,
        TradeSafetyCheckCreate,
        TradeSafetyCheckUpdate,
        DatabaseTradeSafetyCheckManager,
    ]
):
    """
    Trade Safety router with public POST and GET endpoints.

    Unlike standard CRUD routers, this provides:
    - Public POST endpoint (returns full analysis for all users)
    - Public GET endpoint (access with check_id as secure token)
    - No List, Update, or Delete operations
    """

    def __init__(
        self,
        openai_api: OpenAIAPISettings,
        model_settings: TradeSafetyModelSettings,
        system_prompt: str | None = None,
        **kwargs,
    ):
        """
        Initialize with Settings objects for LLM service.

        Args:
            openai_api: OpenAI API settings
            model_settings: Model settings
            system_prompt: Optional custom system prompt (overrides default if provided)
            **kwargs: BaseCrudRouter arguments
        """
        self.openai_api = openai_api
        self.model_settings = model_settings
        self.system_prompt = system_prompt
        super().__init__(**kwargs)

    def _register_routes(self) -> None:
        """Register custom routes instead of standard CRUD"""
        self._register_public_create_route()
        self._register_public_get_route()
        self._register_preview_action()
        # Admin routes
        self._register_list_route()  # GET /trade-safety (Admin only)
        self._register_update_route()  # PATCH /trade-safety/{id} (Admin only)

    def _register_public_create_route(self) -> None:
        """POST /trade-safety - Public endpoint returning full analysis"""

        @self.router.post(
            f"/{self.resource_name}",
            response_model=SingleItemResponseModel,
            summary="Create Trade Safety Check",
            description="""
            Analyze a K-pop merchandise trade for safety issues.

            Returns full analysis with detailed recommendations including:
            - Language barriers (Korean slang translation)
            - Trust issues (scam signal detection)
            - Information gaps (price analysis)
            - Lack of protection (safety checklist)
            """,
            responses={
                200: {
                    "description": "Safety check completed successfully",
                },
                401: {
                    "model": ErrorResponse,
                    "description": "Invalid authentication token",
                },
                422: {"model": ErrorResponse, "description": "Validation error"},
                500: {"model": ErrorResponse, "description": "Internal server error"},
            },
        )
        async def create_check(
            request: TradeSafetyCheckRequest,
            user_id: str | None = Depends(self.get_current_user_id_dep),
            manager: DatabaseTradeSafetyCheckManager = Depends(self.get_manager_dep),
        ):
            """
            Create a new trade safety check.

            Flow:
            1. Analyze trade using LLM (TradeSafetyService)
            2. Convert Request + Analysis → Domain Create schema
            3. Save to database via manager.create() (BaseManager)
            4. Return full analysis for all users
            """
            logger.info(
                "Creating trade safety check: user_id=%s, authenticated=%s",
                user_id or "guest",
                user_id is not None,
            )

            try:
                # Step 1: Analyze trade using LLM
                # Use custom prompt if provided, otherwise TradeSafetyService uses default
                if self.system_prompt:
                    service = TradeSafetyService(
                        openai_api=self.openai_api,
                        model_settings=self.model_settings,
                        system_prompt=self.system_prompt,
                    )
                else:
                    service = TradeSafetyService(
                        openai_api=self.openai_api,
                        model_settings=self.model_settings,
                    )
                analysis = await service.analyze_trade(
                    input_text=request.input_text,
                    output_language=request.output_language,
                )

                # Step 2: Convert API Request → Domain Create schema (type-safe!)
                create_data = TradeSafetyCheckCreate(
                    # User input fields
                    input_text=request.input_text,
                    # System-generated fields
                    user_id=user_id,
                    llm_analysis=analysis.model_dump(),
                    safe_score=analysis.safe_score,
                    expert_advice=None,
                    expert_reviewed=False,
                    expert_reviewed_at=None,
                    expert_reviewed_by=None,
                )

                # Step 3: Save via BaseManager.create()
                check = manager.create(create_data)

                logger.info(
                    "Trade safety check created: id=%s, safe_score=%d, authenticated=%s",
                    check.id,
                    check.safe_score,
                    user_id is not None,
                )

                # Step 4: Return full analysis wrapped in data field
                return SingleItemResponseModel(data=check)

            except ValueError as e:
                # Input validation errors from service
                logger.warning("Validation error in trade safety check: %s", e)
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "detail": str(e),
                        "code": VALIDATION_ERROR,
                    },
                ) from e

    def _register_public_get_route(self) -> None:
        """GET /trade-safety/{check_id} - Public endpoint"""

        @self.router.get(
            f"/{self.resource_name}/{{check_id}}",
            response_model=SingleItemResponseModel,
            summary="Get Trade Safety Check Details",
            description="""
            Retrieve results of a previously created safety check.

            Returns full analysis with detailed recommendations.

            **Access**: Anyone with the check_id URL can view the analysis.
            The check_id acts as a secure access token (UUID).
            """,
            responses={
                200: {"description": "Safety check details retrieved successfully"},
                404: {"model": ErrorResponse, "description": "Check not found"},
            },
        )
        async def get_check(
            check_id: str,
            user_id: str | None = Depends(self.get_current_user_id_dep),
            manager: DatabaseTradeSafetyCheckManager = Depends(self.get_manager_dep),
        ):
            """
            Get results of a safety check.

            Access: Anyone with the check_id URL can view.
            The check_id serves as the access control mechanism.
            """
            # Retrieve check via manager
            check = manager.get_by_id(check_id)

            if not check:
                logger.warning(
                    "Check not found: check_id=%s, user_id=%s",
                    check_id,
                    user_id or "guest",
                )
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "detail": "Trade safety check not found",
                        "code": RESOURCE_NOT_FOUND,
                    },
                )

            logger.info(
                "Retrieved trade safety check: check_id=%s, user_id=%s, owner_id=%s, authenticated=%s",
                check_id,
                user_id or "guest",
                check.user_id or "guest",
                user_id is not None,
            )

            # Return full analysis
            return SingleItemResponseModel(data=check)

    def _register_preview_action(self) -> None:
        """POST /trade-safety/preview - Public endpoint for post metadata preview"""

        @self.router.post(
            f"/{self.resource_name}/preview",
            response_model=PreviewResponse,
            summary="Get Post Preview",
            description="""
            Extract metadata from a social media post URL before running safety analysis.

            Returns post preview including:
            - Platform (Twitter/X)
            - Author username
            - Post creation timestamp
            - Full text content
            - Text preview (first 200 characters)
            - Image URLs

            **Supported platforms**: Twitter/X only
            """,
            responses={
                200: {
                    "description": "Post preview extracted successfully",
                },
                422: {
                    "model": ErrorResponse,
                    "description": "Invalid URL or unsupported platform",
                },
                500: {"model": ErrorResponse, "description": "Internal server error"},
            },
        )
        async def preview_post(request: PreviewRequest):
            """
            Get post metadata preview.

            Flow:
            1. Extract metadata using PreviewService
            2. Return preview data
            """
            logger.info("Fetching post preview: url=%s", request.url)

            try:
                # Step 1: Extract metadata
                preview_service = PreviewService()
                preview = preview_service.preview(request.url)

                logger.info(
                    "Post preview created: platform=%s, author=%s, images=%d",
                    preview.platform,
                    preview.author,
                    len(preview.images),
                )

                # Step 2: Return preview wrapped in data field
                return PreviewResponse(data=preview)

            except ValueError as e:
                # Input validation errors from service
                logger.warning("Validation error in post preview: %s", e)
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "detail": str(e),
                        "code": VALIDATION_ERROR,
                    },
                ) from e


def create_trade_safety_router(
    openai_api: OpenAIAPISettings,
    model_settings: TradeSafetyModelSettings,
    jwt_settings: JWTSettings,
    db_session_factory: sessionmaker,
    manager_factory: TradeSafetyCheckManagerFactory,
    user_info_provider: UserInfoProvider | None,
    system_prompt: str | None = None,
    jwt_audience: str | None = None,
    jwt_accepted_token_type: str | None = None,
) -> APIRouter:
    """
    Create trade safety router with public POST and authenticated GET.

    Args:
        openai_api (OpenAIAPISettings): OpenAI API settings
        model_settings (TradeSafetyModelSettings): Model settings
        jwt_settings (JWTSettings): JWT authentication settings
        db_session_factory (sessionmaker): SQLAlchemy session factory
        manager_factory (TradeSafetyCheckManagerFactory): Factory for creating manager
        user_info_provider (UserInfoProvider | None): UserInfoProvider for authentication
        system_prompt (str | None): Optional custom system prompt for trade safety analysis
        jwt_audience (str | None): Audience (aud) that access tokens must carry.
            Forwarded to BaseCrudRouter. None keeps aioia-core's default behavior.
        jwt_accepted_token_type (str | None): Token kind (type/token_type claim)
            that access tokens must carry. Forwarded to BaseCrudRouter.

    Returns:
        APIRouter: Configured FastAPI router
    """
    # aioia-core < 4.1 does not accept these options, so pass them only when set.
    jwt_options: dict[str, str] = {}
    if jwt_audience is not None:
        jwt_options["jwt_audience"] = jwt_audience
    if jwt_accepted_token_type is not None:
        jwt_options["jwt_accepted_token_type"] = jwt_accepted_token_type

    router = TradeSafetyRouter(
        openai_api=openai_api,
        model_settings=model_settings,
        system_prompt=system_prompt,
        model_class=TradeSafetyCheck,
        create_schema=TradeSafetyCheckCreate,
        update_schema=TradeSafetyCheckUpdate,
        db_session_factory=db_session_factory,
        manager_factory=manager_factory,
        user_info_provider=user_info_provider,
        jwt_secret_key=jwt_settings.secret_key,
        resource_name="trade-safety",
        tags=["Trade Safety"],
        **jwt_options,
    )
    return router.get_router()
