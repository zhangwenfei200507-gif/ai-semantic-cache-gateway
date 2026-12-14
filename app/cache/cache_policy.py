from __future__ import annotations

from dataclasses import dataclass, replace

from app.config.settings import settings


@dataclass(frozen=True)
class CachePolicy:
    """
    Central cache strategy configuration.
    """


    similarity_threshold: float = 0.75


    ttl_seconds: int = 86400


    semantic_enabled: bool = True


    exact_enabled: bool = True


    max_answer_length: int = 20000



    @property
    def enabled(self):
        return self.exact_enabled or self.semantic_enabled

    def for_workspace(self, workspace_id):
        if not settings.database_url or not workspace_id or not str(workspace_id).isdigit():
            return self
        from app.config.settings import load_workspace_settings

        values = load_workspace_settings(workspace_id)
        return replace(self,
            exact_enabled=values.get("exact_cache_enabled", self.exact_enabled),
            semantic_enabled=values.get("semantic_cache_enabled", self.semantic_enabled),
            similarity_threshold=values.get("cache_threshold", self.similarity_threshold),
            ttl_seconds=values.get("cache_ttl", self.ttl_seconds),
            max_answer_length=values.get("cache_max_answer_length", self.max_answer_length),
        )

    @classmethod
    def default(
        cls,
    ) -> "CachePolicy":


        return cls(

            similarity_threshold=float(
                getattr(
                    settings,
                    "cache_threshold",
                    0.75,
                )
            ),

            ttl_seconds=int(
                getattr(
                    settings,
                    "cache_ttl",
                    86400,
                )
            ),

            semantic_enabled=bool(
                getattr(
                    settings,
                    "semantic_cache_enabled",
                    True,
                )
            ),

            exact_enabled=bool(
                getattr(
                    settings,
                    "exact_cache_enabled",
                    True,
                )
            ),

            max_answer_length=int(
                getattr(
                    settings,
                    "cache_max_answer_length",
                    20000,
                )
            ),
        )
