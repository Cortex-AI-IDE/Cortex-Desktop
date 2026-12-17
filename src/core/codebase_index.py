"""Python symbol extraction for the project health map.

Only SymbolExtractor and its Symbol/SymbolType types remain. The CodebaseIndex
class that walked the project and wrote an 18.7 MB index.json was removed: its
only consumer was the symbol_indexer plugin, and the health map parses files
directly.
"""

import ast
import logging
from pathlib import Path
from typing import List, Optional, Union
from dataclasses import dataclass
from enum import Enum

from src.utils.logger import get_logger

log = get_logger("codebase_index")


class SymbolType(Enum):
    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    VARIABLE = "variable"
    IMPORT = "import"
    UNKNOWN = "unknown"


@dataclass
class Symbol:
    """Represents a symbol in the codebase."""
    name: str
    type: SymbolType
    file_path: str
    line: int
    column: int = 0
    parent: Optional[str] = None  # fully qualified parent name, e.g., "ClassName.method"
    docstring: Optional[str] = None
    signature: Optional[str] = None  # for functions/methods
    
    
    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type.value,
            "file_path": self.file_path,
            "line": self.line,
            "column": self.column,
            "parent": self.parent,
            "docstring": self.docstring,
            "signature": self.signature,
        }


class SymbolExtractor(ast.NodeVisitor):
    """AST visitor that extracts symbols from Python code."""
    
    def __init__(self, file_path: Path, source: str):
        self.file_path = file_path
        self.source_lines = source.splitlines()
        self.symbols: List[Symbol] = []
        self._current_class = None
    
    def _get_docstring(self, node) -> Optional[str]:
        """Extract docstring from node."""
        docstring = ast.get_docstring(node)
        return docstring
    
    def _get_source_segment(self, node) -> Optional[str]:
        """Get source code segment for signature."""
        try:
            if hasattr(node, 'lineno') and hasattr(node, 'end_lineno'):
                lines = self.source_lines[node.lineno - 1:node.end_lineno]
                return '\n'.join(lines)
        except Exception:
            pass  # silent-ok: no source text for this node; the caller treats None as absent
        return None
    
    def visit_ClassDef(self, node):
        """Extract class definition."""
        docstring = self._get_docstring(node)
        signature = self._get_source_segment(node)
        
        symbol = Symbol(
            name=node.name,
            type=SymbolType.CLASS,
            file_path=str(self.file_path),
            line=node.lineno,
            column=node.col_offset,
            docstring=docstring,
            signature=signature
        )
        self.symbols.append(symbol)
        
        # Enter class context
        previous_class = self._current_class
        self._current_class = node.name
        self.generic_visit(node)
        self._current_class = previous_class
    
    def visit_FunctionDef(self, node: Union[ast.FunctionDef, ast.AsyncFunctionDef]):
        """Extract function or method definition."""
        docstring = self._get_docstring(node)
        signature = self._get_source_segment(node)
        
        sym_type = SymbolType.METHOD if self._current_class else SymbolType.FUNCTION
        parent = self._current_class
        
        symbol = Symbol(
            name=node.name,
            type=sym_type,
            file_path=str(self.file_path),
            line=node.lineno,
            column=node.col_offset,
            parent=parent,
            docstring=docstring,
            signature=signature
        )
        self.symbols.append(symbol)
        self.generic_visit(node)
    
    def visit_AsyncFunctionDef(self, node):
        self.visit_FunctionDef(node)
    
    def visit_Assign(self, node):
        """Extract variable assignments (top-level only)."""
        # Only track top-level assignments (no parent class/function)
        if self._current_class is None:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbol = Symbol(
                        name=target.id,
                        type=SymbolType.VARIABLE,
                        file_path=str(self.file_path),
                        line=node.lineno,
                        column=node.col_offset
                    )
                    self.symbols.append(symbol)
        self.generic_visit(node)
    
    def visit_Import(self, node):
        """Extract import statements."""
        for alias in node.names:
            symbol = Symbol(
                name=alias.name,
                type=SymbolType.IMPORT,
                file_path=str(self.file_path),
                line=node.lineno,
                column=node.col_offset
            )
            self.symbols.append(symbol)
        self.generic_visit(node)
    
    def visit_ImportFrom(self, node):
        """Extract import from statements."""
        module = node.module or ""
        for alias in node.names:
            full_name = f"{module}.{alias.name}" if module else alias.name
            symbol = Symbol(
                name=full_name,
                type=SymbolType.IMPORT,
                file_path=str(self.file_path),
                line=node.lineno,
                column=node.col_offset
            )
            self.symbols.append(symbol)
        self.generic_visit(node)


