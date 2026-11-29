"""Pytest configuration.

Contract and unit tests import sibling modules under tests/ directly
(for example ``from contract_suite import ...``). This file marks the
directory as a pytest root so those imports resolve without a
``pythonpath`` setting in pyproject.toml.
"""
