"""Runs the phases of a /review-prs run as steps."""

from dataclasses import dataclass

from recipe_api import RecipeScriptApi
from recipe_modules.base import context, file, json, path, raw_io, step

from .api import PrFindings, Review, ReviewResult
from .api import ReviewerSessionApi as API

__all__ = ["API", "DEPS", "PrFindings", "Review", "ReviewResult"]


@dataclass
class DEPS(RecipeScriptApi):
    context: context.API
    file: file.API
    json: json.API
    path: path.API
    raw_io: raw_io.API
    step: step.API
