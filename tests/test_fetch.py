# Copyright (C) 2026 The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unittests for the fetch.py module."""

import os
import subprocess
from typing import Optional
from unittest import mock

import pytest

import fetch


@pytest.mark.parametrize("existing", (None, "0"))
@pytest.mark.parametrize("agent", (False, True))
def test_fetch_file_gcloud_prompts(
    monkeypatch: pytest.MonkeyPatch, existing: Optional[str], agent: bool
) -> None:
    """gcloud is told not to ask anything in an agent session.

    That is whatever the environment has, which is |existing| here.
    """
    if existing is None:
        monkeypatch.delenv("CLOUDSDK_CORE_DISABLE_PROMPTS", raising=False)
    else:
        monkeypatch.setenv("CLOUDSDK_CORE_DISABLE_PROMPTS", existing)
    if agent:
        monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    result = mock.Mock(stdout=b"<manifest/>", stderr=b"")

    with mock.patch.object(subprocess, "run", return_value=result) as run:
        assert fetch.fetch_file("gs://bucket/default.xml") == b"<manifest/>"

    assert run.call_args[0][0][0] == "gcloud"
    # No environment of its own gives gcloud the one that repo has.
    assert run.call_args[1]["env"] == (
        dict(os.environ, CLOUDSDK_CORE_DISABLE_PROMPTS="1") if agent else None
    )
    # repo's own environment stays as it was.
    assert os.environ.get("CLOUDSDK_CORE_DISABLE_PROMPTS") == existing
