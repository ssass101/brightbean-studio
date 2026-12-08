import uuid

from django.db import models

from apps.common.managers import OrgScopedManager
from apps.common.validators import validate_hex_color


class Workspace(models.Model):
    class ApprovalWorkflowMode(models.TextChoices):
        NONE = "none", "None"
        OPTIONAL = "optional", "Optional"
        REQUIRED_INTERNAL = "required_internal", "Required (Internal)"
        REQUIRED_INTERNAL_AND_CLIENT = "required_internal_and_client", "Required (Internal + Client)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="workspaces",
    )
    name = models.CharField(max_length=100)
    icon = models.ImageField(upload_to="workspaces/icons/%Y/%m/", blank=True)
    description = models.CharField(max_length=500, blank=True, default="")
    timezone = models.CharField(max_length=63, blank=True, default="")
    primary_color = models.CharField(max_length=7, blank=True, default="", validators=[validate_hex_color])
    secondary_color = models.CharField(max_length=7, blank=True, default="", validators=[validate_hex_color])
    default_hashtags = models.JSONField(default=list, blank=True)
    default_first_comment = models.TextField(blank=True, default="")
    approval_workflow_mode = models.CharField(
        max_length=40,
        choices=ApprovalWorkflowMode.choices,
        default=ApprovalWorkflowMode.NONE,
    )
    # Brand voice profile — read by AI assistants (via MCP get_workspace) so
    # captions come out in each client's voice. Filled by hand in workspace
    # settings, or proposed by an assistant from past posts and saved through
    # the update_brand_voice tool.
    brand_tone = models.TextField(blank=True, default="")
    brand_audience = models.TextField(blank=True, default="")
    brand_caption_style = models.TextField(blank=True, default="")
    brand_emoji_usage = models.TextField(blank=True, default="")
    brand_keywords = models.JSONField(default=list, blank=True)
    brand_avoid = models.TextField(blank=True, default="")
    brand_voice_updated_at = models.DateTimeField(null=True, blank=True)
    is_archived = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "workspaces_workspace"

    def __str__(self):
        return self.name

    BRAND_VOICE_TEXT_FIELDS = (
        "brand_tone",
        "brand_audience",
        "brand_caption_style",
        "brand_emoji_usage",
        "brand_avoid",
    )

    @property
    def brand_voice(self) -> dict:
        """The brand voice profile as one dict (hashtags reuse ``default_hashtags``)."""
        return {
            "tone": self.brand_tone,
            "audience": self.brand_audience,
            "caption_style": self.brand_caption_style,
            "emoji_usage": self.brand_emoji_usage,
            "keywords": list(self.brand_keywords or []),
            "hashtags": list(self.default_hashtags or []),
            "avoid": self.brand_avoid,
            "updated_at": self.brand_voice_updated_at.isoformat() if self.brand_voice_updated_at else None,
        }

    @property
    def effective_timezone(self):
        return self.timezone or self.organization.default_timezone
