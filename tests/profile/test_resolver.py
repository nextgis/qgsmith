# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
from pathlib import Path

import pytest

from qgsmith.features.profile.probe import (
    ProfileKind,
    QgisProfileError,
    QgisProfileProbe,
)
from qgsmith.features.profile.resolver import (
    ProfileCatalog,
    ProfileDeletionError,
    ProfileError,
    ProfileNameError,
    ProfileResolver,
)
from qgsmith.features.project.configuration import QgisTarget
from qgsmith.features.qgis.distribution import QgisDistribution
from qgsmith.features.qgis.models import QgisCommand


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


def test_scoped_resolution_and_one_time_target_do_not_write(tmp_path):
    resolver = _resolver_for(tmp_path)
    distribution = QgisDistribution.VANILLA
    project = tmp_path / "project"
    catalog = ProfileCatalog(
        resolver.profiles_directory(distribution), project
    )
    user = catalog.create("default")
    isolated = catalog.create("default", ProfileKind.ISOLATED)
    assert catalog.resolve() == user
    assert catalog.resolve(saved=isolated) == isolated
    assert catalog.resolve(kind=ProfileKind.USER, saved=isolated) == user
    target = QgisTarget.for_profile(
        distribution.value, QgisCommand(tmp_path / "qgis"), isolated
    )
    one_time = target.with_profile(
        catalog.resolve(kind=ProfileKind.USER, saved=target.selected_profile)
    )
    assert one_time.profile_kind is ProfileKind.USER
    assert one_time.profile_dir == user.directory
    assert target.profile_kind is ProfileKind.ISOLATED
    assert (
        resolver.resolve(
            distribution,
            "default",
            kind=ProfileKind.ISOLATED,
            project_root=project,
        )
        == isolated.directory
    )
    with pytest.raises(ProfileError, match="--user or --isolated"):
        resolver.resolve(distribution, "default", project_root=project)
    assert not (project / ".qgsmith/configure.json").exists()


@pytest.mark.parametrize(
    "name", ["../victim", "a/b", "a\\b", "C:other", "NUL", "x. ", "\x1b"]
)
def test_invalid_profile_names_never_create_directories(tmp_path, name):
    user_root = tmp_path / "profiles"
    with pytest.raises(ProfileNameError):
        ProfileCatalog(user_root).create(name)
    assert not user_root.exists()


def test_remove_refuses_symlink_root_and_target(tmp_path):
    catalog = ProfileCatalog(tmp_path / "profiles")
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.ini"
    marker.touch()
    root = catalog.root(ProfileKind.USER)
    root.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ProfileError, match="Unsafe"):
        catalog.resolve("outside")
    root.unlink()
    root.mkdir()
    (root / "work").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProfileError, match="Unsafe"):
        catalog.resolve("work")
    assert marker.is_file()


def test_remove_does_not_follow_links_inside_approved_profile(tmp_path):
    catalog = ProfileCatalog(tmp_path / "profiles")
    profile = catalog.create("work")
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.ini"
    marker.touch()
    (profile.directory / "linked").symlink_to(
        outside, target_is_directory=True
    )
    catalog.plan_removal(profile).apply()
    assert not profile.directory.exists()
    assert marker.is_file()


def test_remove_rechecks_directory_identity_after_confirmation(tmp_path):
    catalog = ProfileCatalog(tmp_path / "profiles")
    profile = catalog.create("work")
    plan = catalog.plan_removal(profile)
    moved = profile.directory.rename(tmp_path / "original")
    profile.directory.mkdir()
    (profile.directory / "replacement.ini").touch()
    with pytest.raises(ProfileError, match="changed during confirmation"):
        plan.apply()
    assert moved.is_dir()
    assert (profile.directory / "replacement.ini").is_file()


def test_remove_rejects_mount_inside_profile(tmp_path, monkeypatch):
    catalog = ProfileCatalog(tmp_path / "profiles")
    profile = catalog.create("work")
    mounted = profile.directory / "mounted data"
    mounted.mkdir()
    marker = mounted / "keep.ini"
    marker.touch()
    monkeypatch.setattr(
        "qgsmith.features.profile.resolver._linux_mount_points",
        lambda: {mounted},
    )
    with pytest.raises(ProfileError, match="mount point"):
        catalog.plan_removal(profile)
    assert marker.is_file()


def test_removal_preserves_replacement_swapped_after_verification(
    tmp_path, monkeypatch
):
    catalog = ProfileCatalog(tmp_path / "profiles")
    profile = catalog.create("work")
    (profile.directory / "original.ini").touch()
    plan = catalog.plan_removal(profile)
    original = tmp_path / "original"
    rename = os.rename

    def replace_before_move(source, destination, **kwargs):
        rename(profile.directory, original)
        profile.directory.mkdir()
        (profile.directory / "replacement.ini").touch()
        return rename(source, destination, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(
            "qgsmith.features.profile.resolver.os.rename", replace_before_move
        )
        with pytest.raises(
            ProfileDeletionError, match="preserved the replacement"
        ) as error:
            plan.apply()
    assert (original / "original.ini").is_file()
    assert (error.value.path / "replacement.ini").is_file()
    assert not profile.directory.exists()


@pytest.mark.parametrize(
    "field", ["directory", "plugins_directory", "name", "duplicate"]
)
def test_probe_rejects_inconsistent_profile_paths(tmp_path, field):
    root = tmp_path / "profiles"
    item = {
        "name": "work",
        "directory": str(root / "work"),
        "plugins_directory": str(root / "work/python/plugins"),
    }
    if field != "duplicate":
        item[field] = str(tmp_path / "unexpected")
    data = {
        "root": str(root),
        "profiles": [item, item] if field == "duplicate" else [item],
    }
    with pytest.raises(QgisProfileError, match="profile metadata"):
        QgisProfileProbe.parse_output(json.dumps(data))
