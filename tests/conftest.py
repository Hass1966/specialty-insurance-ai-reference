import json

import pytest

from specialty_ai.config import get_settings
from specialty_ai.rag.chunker import load_corpus
from specialty_ai.rag.index import HybridIndex
from specialty_ai.rules.underwriting import RulesEngine, load_rules


@pytest.fixture(scope="session")
def settings():
    return get_settings()


@pytest.fixture(scope="session")
def chunks(settings):
    return load_corpus(settings.guidelines_dir, settings.wordings_dir)


@pytest.fixture(scope="session")
def index(chunks):
    return HybridIndex(chunks)


@pytest.fixture(scope="session")
def rules(settings):
    return RulesEngine(load_rules(settings.rules_file))


@pytest.fixture(scope="session")
def submissions(settings):
    return {json.loads(line)["submission_id"]: json.loads(line)
            for line in settings.submissions_file.read_text().splitlines()}
