"""Small counter feature created by the agent"""

from __future__ import annotations


async def setup(plugin):
    counter = 0

    def read():
        return {"state": "ready", "value": counter}

    async def act(name, value):
        nonlocal counter
        if name == "inc":
            counter += 1

    async def inc(call, args):
        nonlocal counter
        counter += 1
        return f"counter: {counter}"

    plugin.panel(
        title="Evo demo",
        group="system",
        read=read,
        act=act,
        effect="local",
    )
    plugin.skill(
        "evo_demo_inc",
        model="evo_demo_inc",
        about="Increment evo_demo counter",
        params={"type": "object", "properties": {}},
        effect="local",
        run=inc,
    )
