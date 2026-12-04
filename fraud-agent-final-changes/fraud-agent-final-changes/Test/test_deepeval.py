from deepeval.metrics import AnswerRelevancyMetric
from deepeval.test_case import LLMTestCase
from judge import VertexJudge

judge = VertexJudge(model="gemini-3.8-flash")

metric = AnswerRelevancyMetric(
    threshold=0.7,
    model=judge
)

test_case = LLMTestCase(
    input="What is the capital of France?",
    actual_output="Paris"
)

metric.measure(test_case)

print("Score:", metric.score)
print("Reason:", metric.reason)