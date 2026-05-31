# Baselines

End-to-end baselines for SpecTaBench. Each one consumes [`../spectabench/queries.json`](../spectabench/queries.json) and writes a `prediction` + `eval` per query, all using `gpt-5.4-2026-03-05`. Every baseline exposes the same entry point: `run_spectabench.py`.

| Baseline | Folder | What it is |
|---|---|---|
| AutoGen | [autogen/](autogen) | MagenticOneGroupChat + MultimodalWebSurfer |
| AG2 | [ag2/](ag2) | WebSurferAgent + browser_use |
| AutoGPT | [autogpt/](autogpt) | AutoGPT subprocess agent |
| CrewAI | [crewai/](crewai) | Web Navigator + Schema Analyst crew |
| Sodium-Agent | [sodium-agent/](sodium-agent) | ATP-BFS over the portal |
| GPT-WebSearch | [gpt_websearch/](gpt_websearch) | single LLM call with the OpenAI `web_search` tool |

Run each one from its folder:

```bash
cd <baseline>
export OPENAI_API_KEY=your_key_here
python run_spectabench.py --id 1     # or --all, or --ids 1-10
```

See each folder's `README.md` for setup details and the exact CLI flags it supports.
