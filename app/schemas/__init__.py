"""Pydantic schemas for API request/response serialization."""

from app.schemas.audit import AuditLogListResponse, AuditLogOut
from app.schemas.common import DeleteResponse
from app.schemas.explore import (
    ChartsBundleOut,
    ExploreHomeOut,
    ExploreItemOut,
    ExploreProviderOut,
    ExploreSectionOut,
    MoodCategoryOut,
)
from app.schemas.match_rules import (
    MatchRuleCreate,
    MatchRuleDeleteResponse,
    MatchRuleOut,
    MatchRuleTestResponse,
    MatchRuleTestResult,
    MatchRuleUpdate,
    ReorderInput,
    TestRequest,
    TrackTestInput,
)
from app.schemas.playlists import (
    PlaylistSearchResponse,
    TrackDetail,
    TrackSource,
    TrackTarget,
)
from app.schemas.schedules import (
    CreateScheduledSyncInput,
    ScheduledSyncOut,
    SchedulerReloadResponse,
    SyncNowResponse,
    UpdateScheduledSyncInput,
)
from app.schemas.settings import SettingsOut, SettingsUpdate
from app.schemas.syncs import (
    MatchTrackInput,
    MatchTrackResponse,
    SyncDiffItem,
    SyncDiffResponse,
    SyncRunOut,
    SyncTracksResponse,
    SyncTriggerRequest,
    SyncTriggerResponse,
    UnmatchedTrackOut,
)
from app.schemas.targets import TargetTestRequest, TargetTestResponse

__all__ = [
    # Common
    "DeleteResponse",
    # Audit
    "AuditLogOut",
    "AuditLogListResponse",
    # Match rules
    "MatchRuleOut",
    "MatchRuleCreate",
    "MatchRuleUpdate",
    "MatchRuleDeleteResponse",
    "MatchRuleTestResult",
    "MatchRuleTestResponse",
    "ReorderInput",
    "TrackTestInput",
    "TestRequest",
    # Playlists
    "PlaylistSearchResponse",
    "TrackSource",
    "TrackTarget",
    "TrackDetail",
    # Schedules
    "CreateScheduledSyncInput",
    "UpdateScheduledSyncInput",
    "ScheduledSyncOut",
    "SyncNowResponse",
    "SchedulerReloadResponse",
    # Settings
    "SettingsOut",
    "SettingsUpdate",
    # Syncs
    "SyncTriggerRequest",
    "SyncTriggerResponse",
    "SyncTracksResponse",
    "MatchTrackInput",
    "MatchTrackResponse",
    "SyncRunOut",
    "SyncDiffItem",
    "SyncDiffResponse",
    "UnmatchedTrackOut",
    # Targets
    "TargetTestRequest",
    "TargetTestResponse",
    # Explore
    "ExploreItemOut",
    "ExploreSectionOut",
    "ExploreHomeOut",
    "ChartsBundleOut",
    "MoodCategoryOut",
    "ExploreProviderOut",
]
