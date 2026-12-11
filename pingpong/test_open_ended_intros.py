import pytest

from pingpong import schemas


@pytest.mark.parametrize("intro", ["Consider the previous example.", "", "   "])
@pytest.mark.parametrize(
    "schema, extra",
    [
        (schemas.LectureVideoManifestQuestionV1, {"stop_offset_ms": 1000}),
        (
            schemas.LectureSlideQuestionInput,
            {"mode": "complete", "slide_position": 0},
        ),
    ],
)
def test_open_ended_intro_preserves_authored_text_or_defaults_to_question(
    schema, extra, intro
):
    question = schema(
        type="open_ended",
        question_text="Why does evaporation cool the skin?",
        passing_criteria="Explain that evaporation removes heat.",
        intro_text=intro,
        **extra,
    )

    assert question.intro_text == (intro if intro.strip() else question.question_text)
