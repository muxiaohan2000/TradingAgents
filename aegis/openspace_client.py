"""
aegis/openspace_client.py — Async MCP client for the OpenSpace skill engine

Manages the lifecycle of the ``openspace-mcp`` subprocess and exposes thin
async wrappers around the four MCP tools:
  • search_skills  — find relevant evolved skills (local + cloud)
  • execute_task   — delegate a task to the OpenSpace grounding agent
  • fix_skill      — repair a broken SKILL.md
  • upload_skill   — push an evolved skill to the community cloud

The client is started once at boot and kept alive for the entire session.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

log = logging.getLogger("aegis.openspace")


# ─────────────────────────────────────────────────────────────────────────────
# Result dataclasses
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class SkillSearchResult:
    """One hit returned by search_skills."""
    name: str
    description: str
    local_path: str | None = None
    source: str = "local"               # "local" | "cloud"
    auto_imported: bool = False


@dataclass
class TaskResult:
    """Result of an execute_task call."""
    success: bool
    output: str
    skills_used: list[str] = field(default_factory=list)
    skills_evolved: list[str] = field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Client
# ─────────────────────────────────────────────────────────────────────────────

class OpenSpaceClient:
    """
    Async wrapper around the ``openspace-mcp`` stdio server.

    Usage::

        client = OpenSpaceClient(skill_dirs="./aegis/skills",
                                 workspace="./OpenSpace")
        await client.start()
        results = await client.search_skills("financial report parsing")
        ...
        await client.stop()
    """

    def __init__(
        self,
        skill_dirs: str = "./aegis/skills",
        workspace: str = "./OpenSpace",
        api_key: str | None = None,
        tool_timeout: int = 600,
    ) -> None:
        self._skill_dirs = str(Path(skill_dirs).resolve())
        self._workspace = str(Path(workspace).resolve())
        self._api_key = api_key or os.environ.get("OPENSPACE_API_KEY", "")
        self._tool_timeout = tool_timeout

        self._session: ClientSession | None = None
        self._ctx_stack: list = []  # context manager stack for cleanup
        self._started = False

    # ── Lifecycle ─────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start the openspace-mcp subprocess and initialise the MCP session."""
        if self._started:
            return

        env = {
            **os.environ,
            "OPENSPACE_HOST_SKILL_DIRS": self._skill_dirs,
            "OPENSPACE_WORKSPACE": self._workspace,
        }
        if self._api_key:
            env["OPENSPACE_API_KEY"] = self._api_key

        server_params = StdioServerParameters(
            command="openspace-mcp",
            args=[],
            env=env,
        )

        # stdio_client is an async context manager that yields (read, write)
        self._stdio_cm = stdio_client(server_params)
        read_stream, write_stream = await self._stdio_cm.__aenter__()

        self._session_cm = ClientSession(read_stream, write_stream)
        self._session = await self._session_cm.__aenter__()

        await self._session.initialize()
        self._started = True

        # Log available tools
        tools_result = await self._session.list_tools()
        tool_names = [t.name for t in tools_result.tools]
        log.info("OpenSpace MCP started — tools: %s", tool_names)

    async def stop(self) -> None:
        """Shut down the MCP session and kill the subprocess."""
        if not self._started:
            return

        try:
            if self._session_cm:
                await self._session_cm.__aexit__(None, None, None)
        except Exception:
            log.debug("OpenSpace session close error (ignored)", exc_info=True)

        try:
            if self._stdio_cm:
                await self._stdio_cm.__aexit__(None, None, None)
        except Exception:
            log.debug("OpenSpace stdio close error (ignored)", exc_info=True)

        self._session = None
        self._started = False
        log.info("OpenSpace MCP stopped")

    @property
    def is_running(self) -> bool:
        return self._started and self._session is not None

    # ── MCP tool wrappers ─────────────────────────────────────────────────

    async def search_skills(
        self,
        query: str,
        source: str = "all",
        limit: int = 10,
    ) -> list[SkillSearchResult]:
        """Search for relevant skills matching *query*."""
        self._ensure_started()

        try:
            result = await self._session.call_tool(
                "search_skills",
                {"query": query, "source": source, "limit": limit},
            )
        except Exception:
            log.warning("OpenSpace search_skills failed for query=%r", query,
                        exc_info=True)
            return []

        return self._parse_search_results(result)

    async def execute_task(
        self,
        task: str,
        context: str = "",
    ) -> TaskResult:
        """
        Delegate a task to OpenSpace's grounding agent.

        *task* is a natural-language description.  *context* is optional
        supplementary information (e.g. ticker data, prior research).
        """
        self._ensure_started()

        args: dict = {"task": task}
        if context:
            args["context"] = context

        try:
            result = await self._session.call_tool("execute_task", args)
        except Exception:
            log.warning("OpenSpace execute_task failed for task=%r", task,
                        exc_info=True)
            return TaskResult(success=False, output="OpenSpace execute_task error")

        return self._parse_task_result(result)

    async def fix_skill(self, skill_path: str, error_info: str = "") -> bool:
        """Ask OpenSpace to repair a broken skill."""
        self._ensure_started()

        args: dict = {"skill_path": skill_path}
        if error_info:
            args["error_info"] = error_info

        try:
            result = await self._session.call_tool("fix_skill", args)
            return not result.isError
        except Exception:
            log.warning("OpenSpace fix_skill failed for %s", skill_path,
                        exc_info=True)
            return False

    async def upload_skill(self, skill_path: str) -> bool:
        """Upload a locally evolved skill to the cloud community."""
        self._ensure_started()

        try:
            result = await self._session.call_tool(
                "upload_skill", {"skill_path": skill_path},
            )
            return not result.isError
        except Exception:
            log.warning("OpenSpace upload_skill failed for %s", skill_path,
                        exc_info=True)
            return False

    # ── Helpers ───────────────────────────────────────────────────────────

    def _ensure_started(self) -> None:
        if not self._started or self._session is None:
            raise RuntimeError("OpenSpaceClient not started — call start() first")

    @staticmethod
    def _parse_search_results(result) -> list[SkillSearchResult]:
        """Parse MCP CallToolResult into SkillSearchResult list."""
        hits: list[SkillSearchResult] = []
        if result.isError:
            log.warning("search_skills returned error: %s", result.content)
            return hits

        for content_item in result.content:
            text = getattr(content_item, "text", "")
            if not text:
                continue
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                # Plain text result — best effort
                hits.append(SkillSearchResult(name="unknown", description=text))
                continue

            if isinstance(data, list):
                for item in data:
                    hits.append(SkillSearchResult(
                        name=item.get("name", "unknown"),
                        description=item.get("description", ""),
                        local_path=item.get("local_path"),
                        source=item.get("source", "local"),
                        auto_imported=item.get("auto_imported", False),
                    ))
            elif isinstance(data, dict):
                # Single result or wrapped
                items = data.get("results", data.get("skills", [data]))
                if isinstance(items, dict):
                    items = [items]
                for item in items:
                    hits.append(SkillSearchResult(
                        name=item.get("name", "unknown"),
                        description=item.get("description", ""),
                        local_path=item.get("local_path"),
                        source=item.get("source", "local"),
                        auto_imported=item.get("auto_imported", False),
                    ))

        return hits

    @staticmethod
    def _parse_task_result(result) -> TaskResult:
        """Parse MCP CallToolResult into TaskResult."""
        if result.isError:
            error_text = ""
            for item in result.content:
                error_text += getattr(item, "text", "")
            return TaskResult(success=False, output=error_text or "Unknown error")

        output_parts: list[str] = []
        for item in result.content:
            text = getattr(item, "text", "")
            if text:
                output_parts.append(text)

        output = "\n".join(output_parts)

        # Try to extract structured info from output
        skills_used: list[str] = []
        skills_evolved: list[str] = []
        try:
            data = json.loads(output)
            if isinstance(data, dict):
                skills_used = data.get("skills_used", [])
                skills_evolved = data.get("skills_evolved", [])
                output = data.get("output", data.get("result", output))
        except (json.JSONDecodeError, TypeError):
            pass

        return TaskResult(
            success=True,
            output=output,
            skills_used=skills_used,
            skills_evolved=skills_evolved,
        )
