"""The brand voice section of workspace settings."""

from django.urls import reverse

from tests.test_member_role_authorization import RoleAuthorizationBase


class BrandVoiceSettingsTests(RoleAuthorizationBase):
    def _url(self):
        return reverse("workspaces:settings", kwargs={"workspace_id": self.ws.id})

    def _form(self, **overrides):
        data = {
            "action": "save_brand_voice",
            "brand_tone": "  Cercano  ",
            "brand_audience": "Familias",
            "brand_caption_style": "Cortos",
            "brand_emoji_usage": "Pocos",
            "brand_keywords": "masa madre, pan, masa madre\nartesanal",
            "default_hashtags": "#pan rico, #artesanal",
            "brand_avoid": "Precios",
        }
        data.update(overrides)
        return data

    def test_owner_saves_brand_voice(self):
        self._as("owner")
        response = self.client.post(self._url(), self._form())
        assert response.status_code == 302
        self.ws.refresh_from_db()
        assert self.ws.brand_tone == "Cercano"
        assert self.ws.brand_keywords == ["masa madre", "pan", "artesanal"]
        assert self.ws.default_hashtags == ["#pan", "#rico", "#artesanal"]
        assert self.ws.brand_avoid == "Precios"
        assert self.ws.brand_voice_updated_at is not None
        assert self.ws.name == "Original name"

    def test_editor_cannot_save_brand_voice(self):
        self._as("editor")
        response = self.client.post(self._url(), self._form())
        assert response.status_code == 403
        self.ws.refresh_from_db()
        assert self.ws.brand_tone == ""

    def test_settings_page_shows_section(self):
        self._as("owner")
        self.ws.brand_tone = "Divertido"
        self.ws.save()
        response = self.client.get(self._url())
        assert response.status_code == 200
        assert b"Voz de marca" in response.content
        assert b"Divertido" in response.content

    def test_single_save_button_saves_name_and_brand_voice(self):
        self._as("owner")
        data = self._form(name="Nuevo nombre")
        data.pop("action")
        response = self.client.post(self._url(), data)
        assert response.status_code == 302
        self.ws.refresh_from_db()
        assert self.ws.name == "Nuevo nombre"
        assert self.ws.brand_tone == "Cercano"
        assert self.ws.default_hashtags == ["#pan", "#rico", "#artesanal"]

    def test_saving_unchanged_voice_keeps_timestamp(self):
        self._as("owner")
        self.client.post(self._url(), self._form())
        self.ws.refresh_from_db()
        first = self.ws.brand_voice_updated_at
        data = self._form(name="Otro")
        data.pop("action")
        data["brand_tone"] = "Cercano"
        data["brand_keywords"] = "masa madre, pan, artesanal"
        data["default_hashtags"] = "#pan #rico #artesanal"
        self.client.post(self._url(), data)
        self.ws.refresh_from_db()
        assert self.ws.brand_voice_updated_at == first
