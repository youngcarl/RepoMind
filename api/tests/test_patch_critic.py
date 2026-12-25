import pytest
from repomind import patch_critic as critic
from repomind import provider

PATCH = "--- a/src/a.py\n+++ b/src/a.py\n@@ -32 +32 @@\n-a\n+b\n"


def test_review_has_no_grade_fields():
    src = "prefix\n" * 31 + "body\n" + "tail\n" * 500
    doc = critic.payload("parse examples", "src/a.py", src, PATCH)
    assert set(doc) == {"path", "question", "original", "proposal"}
    assert "32: body" in doc["original"] and "500: tail" not in doc["original"]
    assert provider.structured_format(critic.Critique)["json_schema"]["strict"]


@pytest.mark.parametrize("bad", ["../src/a.py", "src/b.py", "./src/a.py", "a.env"])
def test_mismatch(bad):
    with pytest.raises(ValueError):
        critic.payload("hi", bad, "pass", PATCH)


def test_reject_sensitive():
    with pytest.raises(ValueError):
        critic.payload("hi", "src/a.py", "password='synthetic'", PATCH)
    with pytest.raises(ValueError):
        critic.payload("hi", "src/a.py", "pass", PATCH.split("@@")[0])


def test_critic_proof():
    data = critic.Critique(
        **{k: "import kit\nassert kit.run(1)==3" for k in critic.Critique.model_fields}
    )
    rows = critic.seal(data)
    assert critic.programs(rows) == (data.omission, "", "", "")
    rows[0]["source"] = "pass"
    with pytest.raises(ValueError):
        critic.programs(rows)
