from deepeval.models import DeepEvalBaseLLM
from google import genai
from google.genai import types


class VertexJudge(DeepEvalBaseLLM):
    def __init__(
        self,
        model="gemini-4-argon",
        project="prj-imp-act-fraud",
        location="global",
    ):
        self.model_name = model

        self.client = genai.Client(
            vertexai=True,
            project=project,
            location=location,
        )

    def load_model(self):
        return self.client

    def _config(self, schema=None):
        cfg = types.GenerateContentConfig(
            temperature=0
        )

        if schema is not None:
            cfg.response_mime_type = "application/json"
            cfg.response_schema = schema

        return cfg

    def generate(self, prompt, schema=None):
        response = self.client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=self._config(schema),
        )

        return (
            schema.model_validate_json(response.text)
            if schema
            else response.text
        )

    async def a_generate(self, prompt, schema=None):
        response = await self.client.aio.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=self._config(schema),
        )

        return (
            schema.model_validate_json(response.text)
            if schema
            else response.text
        )

    def get_model_name(self):
        return self.model_name