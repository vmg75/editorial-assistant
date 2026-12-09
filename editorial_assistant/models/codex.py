import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .base import ModelError


class Codex:
    """Run with the deployment account's Codex authentication."""

    def complete(self, model: str, instruction: str, material: str) -> str:
        prompt = f"{instruction}\n\nДанные задачи (JSON):\n{json.dumps(material, ensure_ascii=False)}"
        try:
            with TemporaryDirectory(prefix="editorial-codex-") as directory:
                output = Path(directory) / "answer.txt"
                subprocess.run(
                    [
                        "codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                        "--ephemeral", "--ignore-user-config", "--disable", "shell_tool",
                        "--disable", "apps", "--disable", "hooks", "--disable", "image_generation",
                        "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                        "-c", "mcp_servers={}", "-m", model, "-o", str(output), "-",
                    ],
                    cwd=directory,
                    input=prompt,
                    text=True,
                    encoding="utf-8",
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=180,
                )
                answer = output.read_text(encoding="utf-8").strip()
        except (OSError, subprocess.SubprocessError):
            raise ModelError("Codex не смог завершить задачу.") from None
        if not answer:
            raise ModelError("Codex не вернул текст.")
        return answer
