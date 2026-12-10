"""Compatibility entry point: targeted tools share the production evidence builder."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scraper"))
from conditional_reconstruction import reconstruct, proof
