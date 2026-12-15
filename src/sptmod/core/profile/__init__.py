"""Collecting a mod's content IDs and finding their residue in profiles."""

from sptmod.core.profile.files import (
    parse_profile,
    profile_content,
    profile_paths,
    profile_summaries,
)
from sptmod.core.profile.ids import ModIds, all_ids, collect_mod_ids
from sptmod.core.profile.scan import (
    CheckResult,
    check_all,
    clean_document,
    find_residues,
)
from sptmod.core.profile.vanilla import read_vanilla_ids, without_vanilla

__all__ = [
    "CheckResult",
    "ModIds",
    "all_ids",
    "check_all",
    "clean_document",
    "collect_mod_ids",
    "find_residues",
    "parse_profile",
    "profile_content",
    "profile_paths",
    "profile_summaries",
    "read_vanilla_ids",
    "without_vanilla",
]
