import json
import os
import sys

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI


def model_config() -> tuple[str, str, str]:
    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = os.getenv("LLM_MODEL")

    if not api_key or not base_url or not model:
        raise RuntimeError("请设置 LLM_API_KEY、LLM_BASE_URL 和 LLM_MODEL。")
    return api_key, base_url, model


def ask_model(prompt: str) -> str:
    api_key, base_url, model = model_config()
    with OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=45.0,
        max_retries=0,
    ) as client:
        completion = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            stream=False,
            reasoning_effort="high",
            extra_body={"thinking": {"type": "enabled"}},
        )

    answer = completion.choices[0].message.content if completion.choices else None
    if not answer or not answer.strip():
        raise RuntimeError("模型没有返回可显示的文字。")

    return answer


def main() -> None:
    request = json.load(sys.stdin)
    prompt = request.get("prompt") if isinstance(request, dict) else None

    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("请输入问题。")

    answer = ask_model(prompt.strip())
    print(json.dumps({"answer": answer}))


if __name__ == "__main__":
    try:
        main()
    except APITimeoutError:
        print("模型请求超时，请重试。", file=sys.stderr)
        raise SystemExit(1)
    except APIConnectionError:
        print("无法连接模型服务，请检查网络和 API 地址。", file=sys.stderr)
        raise SystemExit(1)
    except APIStatusError as error:
        print(f"模型服务返回 HTTP {error.status_code}。", file=sys.stderr)
        raise SystemExit(1)
    except (ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
