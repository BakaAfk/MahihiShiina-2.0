"""Domain mixins composed by `utils.economy_db.EconomyDB`."""

from utils.economy_mixins.casino import CasinoMixin
from utils.economy_mixins.cccd import CccdMixin
from utils.economy_mixins.cultivation import CultivationMixin
from utils.economy_mixins.pathway import PathwayMixin
from utils.economy_mixins.pets import PetsMixin
from utils.economy_mixins.shop import ShopMixin
from utils.economy_mixins.stories import StoriesMixin

__all__ = [
    "CasinoMixin",
    "CccdMixin",
    "CultivationMixin",
    "PathwayMixin",
    "PetsMixin",
    "ShopMixin",
    "StoriesMixin",
]
