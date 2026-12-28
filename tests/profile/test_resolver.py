from pathlib import Path

import pytest

from qgsmith.features.profile.resolver import ProfileError, ProfileResolver
from qgsmith.features.qgis.distribution import QgisDistribution


def _resolver_for(tmp_path: Path) -> ProfileResolver:
    return ProfileResolver(
        system="Linux",
        home=tmp_path,
        appdata=tmp_path,
    )


def test_profile_resolver_uses_default_when_multiple_profiles(
    tmp_path: Path,
) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "beta").mkdir()
    (profiles / "profiles.ini").write_text(
        "[core]\ndefaultProfile=beta\n", encoding="utf-8"
    )

    resolved = _resolver_for(tmp_path).resolve(
        QgisDistribution.VANILLA, profile="alpha"
    )

    assert resolved == profiles / "alpha"


def test_profile_resolver_rejects_unknown_profile(tmp_path: Path) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "profiles.ini").write_text(
        "[core]\ndefaultProfile=alpha\n", encoding="utf-8"
    )

    with pytest.raises(ProfileError, match="not found"):
        _resolver_for(tmp_path).resolve(
            QgisDistribution.VANILLA, profile="missing"
        )


def test_profile_resolver_requires_explicit_choice_without_tty(
    tmp_path: Path,
) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "beta").mkdir()
    (profiles / "profiles.ini").write_text(
        "[core]\ndefaultProfile=beta\n", encoding="utf-8"
    )

    with pytest.raises(ProfileError, match="--profile"):
        _resolver_for(tmp_path).resolve(QgisDistribution.VANILLA)


def test_profile_resolver_single_profile_needs_no_choice(
    tmp_path: Path,
) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "only").mkdir(parents=True)

    resolved = _resolver_for(tmp_path).resolve(QgisDistribution.VANILLA)

    assert resolved == profiles / "only"


def test_profile_resolver_delegates_choice_and_honors_cancellation(tmp_path):
    resolver = _resolver_for(tmp_path)
    distribution = QgisDistribution.VANILLA
    profiles = resolver.profiles_directory(distribution)
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "beta").mkdir()
    (profiles / "profiles.ini").write_text("[core]\ndefaultProfile=beta\n")

    def choose(names, default):
        assert names == ("alpha", "beta") and default == "beta"
        return default

    assert resolver.resolve(distribution, choose=choose) == profiles / "beta"
    with pytest.raises(ProfileError, match="cancelled"):
        resolver.resolve(distribution, choose=lambda names, default: None)
