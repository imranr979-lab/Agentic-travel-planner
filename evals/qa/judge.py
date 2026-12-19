"""Judge models for the LLM-graded metrics.

  none   no judge: only the heuristic (no-LLM) metrics run
  stub   a deterministic fake judge that returns schema-shaped placeholder answers. It proves the wiring of the
         LLM-graded metrics end to end; its SCORES MEAN NOTHING and are never used for a quality gate
  groq   the same Groq model family the app uses (needs GROQ_API_KEY). Any LangChain chat model works the same way
"""
from __future__ import annotations

import os
import types
import typing


def _fill(schema):
    """Build a pydantic instance from a schema with harmless placeholder values."""
    values = {}
    for name, f in schema.model_fields.items():
        values[name] = _placeholder(f.annotation)
    return schema(**values)


def _placeholder(tp):
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin in (typing.Union, types.UnionType):
        non_none = [a for a in args if a is not type(None)]
        return _placeholder(non_none[0]) if non_none else None
    if origin is list:
        inner = args[0] if args else str
        return [_placeholder(inner)]
    if origin is typing.Literal:
        return args[0]
    if hasattr(tp, "model_fields"):
        return _fill(tp)
    if tp is bool:
        return True
    if tp is int:
        return 1
    if tp is float:
        return 1.0
    return "yes"


def deepeval_judge(kind: str):
    if kind in ("", "none"):
        return None
    from deepeval.models import DeepEvalBaseLLM

    if kind == "stub":
        class Stub(DeepEvalBaseLLM):
            def __init__(self):
                pass

            def load_model(self):
                return self

            def get_model_name(self):
                return "stub-judge"

            def generate(self, prompt, schema=None):
                return _fill(schema) if schema is not None else "yes"

            async def a_generate(self, prompt, schema=None):
                return self.generate(prompt, schema)
        return Stub()

    class LangChainJudge(DeepEvalBaseLLM):
        def __init__(self, chat):
            self.chat = chat

        def load_model(self):
            return self.chat

        def get_model_name(self):
            return getattr(self.chat, "model_name", "langchain-judge")

        def generate(self, prompt, schema=None):
            if schema is not None:
                return self.chat.with_structured_output(schema).invoke(prompt)
            return self.chat.invoke(prompt).content

        async def a_generate(self, prompt, schema=None):
            return self.generate(prompt, schema)
    return LangChainJudge(_chat(kind))


def ragas_judge(kind: str):
    if kind in ("", "none", "stub"):
        return None                                            # RAGAS LLM metrics need a real judge; stub is DeepEval-only
    from ragas.llms import LangchainLLMWrapper
    return LangchainLLMWrapper(_chat(kind))


def _chat(kind: str):
    if kind == "groq":
        from langchain_groq import ChatGroq
        return ChatGroq(model=os.getenv("QA_JUDGE_MODEL", "openai/gpt-oss-120b"), temperature=0)
    raise ValueError(f"unknown judge '{kind}' (use none, stub or groq)")
