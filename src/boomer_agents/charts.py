"""One chart, by hand."""

from __future__ import annotations


def cost_chart(points: list[tuple[int, float, float]]) -> str:
    """Modelled cost per agent: [(agents, org chart, reply-all)]."""
    width, height, left, right, top, bottom = 760, 400, 64, 150, 84, 56
    most_x, peak = max(p[0] for p in points), max(max(p[1:]) for p in points)
    step = next(s for s in (0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5) if peak / s <= 5)
    most_y = step * (int(peak / step) + 1)

    def x(value: float) -> float:
        return left + value / most_x * (width - left - right)

    def y(value: float) -> float:
        return height - bottom - value / most_y * (height - top - bottom)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" font-family="system-ui, sans-serif" role="img" '
        'aria-label="Modelled cost per agent: the org chart stays flat while reply-all climbs with headcount">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        '<text x="24" y="32" font-size="17" font-weight="600" fill="#191919">The org chart is a scaling technique</text>',
        '<text x="24" y="54" font-size="13" fill="#666666">Cost per agent to answer one question, Claude Opus 5.5 '
        '(modelled, simulated office)</text>',
    ]
    tick = 0.0
    while tick <= most_y + 1e-9:
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" stroke="#e6e6e6"/>'
                   f'<text x="{left - 10}" y="{y(tick) + 4:.1f}" font-size="12" fill="#666666" text-anchor="end">${tick:.2f}</text>')
        tick += step
    for agents, *_ in points:
        out.append(f'<text x="{x(agents):.1f}" y="{height - bottom + 20}" font-size="12" fill="#666666" text-anchor="middle">{agents}</text>')
    out.append(f'<text x="{(left + width - right) / 2}" y="{height - 12}" font-size="12" fill="#666666" text-anchor="middle">Agents</text>')
    for index, color, name in ((2, "#f47230", "Reply-all"), (1, "#257de0", "Org chart")):
        path = " ".join(f"{x(p[0]):.1f},{y(p[index]):.1f}" for p in points)
        out.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
        out += [f'<circle cx="{x(p[0]):.1f}" cy="{y(p[index]):.1f}" r="5" fill="{color}" stroke="#ffffff" stroke-width="2"/>'
                for p in points]
        last = points[-1]
        out.append(f'<text x="{x(last[0]) + 14:.1f}" y="{y(last[index]) + 4:.1f}" font-size="13" fill="#191919">'
                   f'{name} ${last[index]:.2f}</text>')
    return "\n".join([*out, "</svg>\n"])
