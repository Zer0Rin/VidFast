"""Shared deterministic placement for nodes created by background canvas runs."""

NODE_SIZES = {
    "asset": (220, 230),
    "prompt": (208, 112),
    "llm": (208, 160),
    "image_generation": (208, 190),
    "video_generation": (208, 190),
    "comfyui": (208, 150),
    "group": (260, 150),
    "loop": (208, 150),
    "result": (240, 200),
}

GAP = 24


def _size(node):
    return NODE_SIZES.get(node.get("type"), (240, 180))


def _overlaps(position, size, node):
    other = node.get("position") or {}
    other_width, other_height = _size(node)
    x, y = position["x"], position["y"]
    width, height = size
    other_x, other_y = other.get("x", 0), other.get("y", 0)
    return (x < other_x + other_width + GAP and
            x + width + GAP > other_x and
            y < other_y + other_height + GAP and
            y + height + GAP > other_y)


def result_position(nodes, source_position):
    """Place a result near its source without covering any existing card."""
    start_x = source_position["x"] + 320
    start_y = source_position["y"]
    result_size = NODE_SIZES["result"]
    vertical_step = result_size[1] + GAP
    horizontal_step = result_size[0] + GAP
    offsets = [0]
    for distance in range(1, 25):
        offsets.extend((-distance * vertical_step, distance * vertical_step))
    for column in range(24):
        x = start_x + column * horizontal_step
        for offset in offsets:
            candidate = {"x": x, "y": start_y + offset}
            if not any(_overlaps(candidate, result_size, node) for node in nodes):
                return candidate
    return {"x": start_x + 24 * horizontal_step, "y": start_y}


__all__ = ["NODE_SIZES", "result_position"]
