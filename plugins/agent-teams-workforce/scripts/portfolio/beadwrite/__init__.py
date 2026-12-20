"""Write one Story, a Story's Tasks, or the edges between Tasks into beads.

Each command writes one Story, a Story's Tasks, or edges. It reads the documents its caller hands
it by path (`StoryFiles`, `SpanStories`) and is keyed by the durable elaboration key: a Story or
Task no bead under its parent carries is created, an open one that carries it is updated where it
differs, and any other is left as it is. The plans (`plan_story_tasks`, `plan_task_edges`) read the
saved documents only and run no `bd` command. Every write is a coroutine over the `atw.ports.Beads`
port that the `beadgraph.Writer` it is handed carries; a bead is created only through
`atw.beads.create.create_bead`. A rerun repairs a write that failed part-way, because every
write is keyed.

The package's modules: `common` (shared helpers), `task_text` (a Task's text and metadata), `plan`
(the Story's Task plan), `correction`, `matching`, `stories`, `tasks`, `foreign` (blockers in
other Epics), `replace`, `edges`,
`span`, `closure`, `edge_plan`, `epic_edges`, `prerequisites` and `retire`. This module names
the commands callers use.
"""

from beadwrite.closure import closure_task_edges
from beadwrite.common import task_started
from beadwrite.correction import add_corrective_tasks
from beadwrite.edge_plan import closed_cycles, plan_task_edges, standing_task_edges
from beadwrite.edges import write_story_task_edges
from beadwrite.epic_edges import write_all_task_edges
from beadwrite.plan import plan_story_tasks
from beadwrite.replace import replace_tasks
from beadwrite.retire import retire_superseded_tasks
from beadwrite.span import span_tasks
from beadwrite.stories import stories_without_tasks, write_story
from beadwrite.tasks import write_story_tasks, write_task

__all__ = [
    "add_corrective_tasks",
    "closed_cycles",
    "closure_task_edges",
    "plan_story_tasks",
    "plan_task_edges",
    "replace_tasks",
    "retire_superseded_tasks",
    "span_tasks",
    "standing_task_edges",
    "stories_without_tasks",
    "task_started",
    "write_all_task_edges",
    "write_story",
    "write_story_task_edges",
    "write_story_tasks",
    "write_task",
]
