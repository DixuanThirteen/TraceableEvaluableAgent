"""一批 PR 问题只解析一次配置，聊天的会话覆盖不会传入实验。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from .agent import run_query
from .history import History
from .model_config import ModelConfig, resolve_model_config
from .validation import extract_pr, validate_repository


@dataclass(frozen=True, slots=True)
class Experiment:
    config: ModelConfig

    @classmethod
    def freeze(cls, request: dict | None = None, *, thinking: str | None = None):
        config = resolve_model_config(request)
        if thinking is not None:
            config = replace(config, thinking=thinking)
        config.validate_tools()
        return cls(config)

    async def run(
        self,
        history: History,
        repository: str,
        questions: Sequence[str],
        *,
        on_result: Callable[[dict], None],
    ) -> bool:
        repository = validate_repository(repository)
        cases = tuple(questions)
        # 先检查完整批次，避免部分请求计费后才发现编号或仓库有误。
        for question in cases:
            extract_pr(question, repository)
        succeeded = True
        for question in cases:
            task = await run_query(
                history, repository, question, config=self.config, experiment=True
            )
            on_result(task)
            if task["status"] != "succeeded":
                succeeded = False
        return succeeded
