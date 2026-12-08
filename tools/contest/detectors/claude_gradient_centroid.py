"""Claude #2b: same as claude_gradient, centre by E-weighted centroid."""
from .claude_gradient import Gradient, K230_OPS  # noqa: F401


def make(ctx):
    return Gradient(ctx, mode="centroid")
