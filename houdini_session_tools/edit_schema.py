"""MCP-only typed edit schema. Never imported by Houdini's embedded bridge."""
from typing import Annotated, Literal, Union
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class AtNode(Edit):
    path: str = Field(min_length=1)


class Create(Edit):
    op: Literal['create']
    parent: str
    type: str
    name: str


class SetParms(AtNode):
    op: Literal['set_parms']
    values: dict[str, Union[int, float, bool, str, list[Union[int, float, bool, str]]]]


class Expression(AtNode):
    op: Literal['expression']
    parameter: str
    value: str
    language: Literal['hscript', 'python'] = 'hscript'


class Snippet(AtNode):
    op: Literal['snippet']
    code: str


class Connect(AtNode):
    op: Literal['connect']
    input: int = Field(ge=0)
    source: str | None
    output: int = Field(default=0, ge=0)


class Rename(AtNode):
    op: Literal['rename']
    name: str


class ReplaceType(AtNode):
    op: Literal['replace_type']
    type: str = Field(min_length=1)
    preserve_controls: list[str] = Field(default_factory=list, max_length=100)
    parameter_map: dict[str, str] = Field(default_factory=dict)
    input_map: dict[int, Annotated[int, Field(ge=0)]] = Field(default_factory=dict)
    discard_contents: bool = False


class Position(AtNode):
    op: Literal['position']
    value: list[float] = Field(min_length=2, max_length=2)


class Color(AtNode):
    op: Literal['color']
    value: list[float] = Field(min_length=3, max_length=3)


class Comment(AtNode):
    op: Literal['comment']
    value: str


class Flag(AtNode):
    op: Literal['display', 'render']
    value: bool


class Delete(AtNode):
    op: Literal['delete']


class Unlock(AtNode):
    op: Literal['unlock']


class Control(Edit):
    name: str
    label: str | None = None
    type: Literal['float', 'int', 'vector', 'color', 'toggle', 'string', 'menu'] | None = None
    default: Union[int, float, bool, str, list[float]] = 0
    menu_items: list[str] | None = Field(default=None, max_length=200)
    menu_labels: list[str] | None = Field(default=None, max_length=200)
    min: float = 0
    max: float = 10
    help: str = ''
    hidden: bool = False
    # Per-instance field of an existing multiparm block: name must contain #. Existing
    # instances keep their values; insert after another field of the block (default: at the end).
    multiparm: str | None = None
    after: str | None = None


class AddControls(AtNode):
    op: Literal['add_controls']
    controls: list[Control]
    folder: str | list[str] | None = None
    folder_style: Literal['tabs', 'simple', 'collapsible'] = 'tabs'  # for folders this edit creates


class MoveControls(AtNode):
    op: Literal['move_controls']
    names: list[str]
    folder: str | list[str]
    create_folder: bool = False
    folder_style: Literal['tabs', 'simple', 'collapsible'] = 'tabs'


class RenameFolder(AtNode):
    op: Literal['rename_folder']
    folder: str | list[str]
    label: str


class BoxCreate(AtNode):
    op: Literal['box_create']
    name: str
    label: str = ''
    color: list[float] | None = Field(default=None, min_length=3, max_length=3)
    members: list[str] = []
    fit: bool = True


class BoxUpdate(AtNode):
    op: Literal['box_update']
    name: str
    label: str | None = None
    color: list[float] | None = Field(default=None, min_length=3, max_length=3)
    position: list[float] | None = Field(default=None, min_length=2, max_length=2)
    size: list[float] | None = Field(default=None, min_length=2, max_length=2)


class BoxMembers(AtNode):
    op: Literal['box_members']
    name: str
    members: list[str]
    mode: Literal['add', 'remove', 'set'] = 'add'
    fit: bool = False


class BoxAction(AtNode):
    op: Literal['box_fit', 'box_delete']
    name: str


NetworkEdit = Annotated[Union[Create, SetParms, Expression, Snippet, Connect, Rename, ReplaceType,
    Position, Color, Comment, Flag, Delete, Unlock, AddControls, MoveControls, RenameFolder,
    BoxCreate, BoxUpdate, BoxMembers, BoxAction], Field(discriminator='op')]


class Literal_(Edit):
    find: str = Field(min_length=1, description='Exact text to find in the snippet.')
    replace: str = Field(description='Text to put in its place.')
    expected_count: int = Field(ge=1, le=1000, description='How many times find occurs; any other count '
                                'rejects the edit with nothing changed.')


class ReplaceLiterals(AtNode):
    """Literal text replacement in a wrangle's snippet, e.g. {"op": "replace", "path": "/obj/geo1/wrangle1",
    "replacements": [{"find": "f@pscale = 0.1;", "replace": "f@pscale = 0.2;", "expected_count": 1}]}."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, json_schema_extra={'examples': [
        {'op': 'replace', 'path': '/obj/geo1/wrangle1',
         'replacements': [{'find': 'f@pscale = 0.1;', 'replace': 'f@pscale = 0.2;', 'expected_count': 1}]}]})
    op: Literal['replace']
    replacements: list[Literal_] = Field(min_length=1, max_length=20, description=(
        'List of {find, replace, expected_count}; find/replace are not top-level keys of the edit.'))


# The unified edit tool accepts every network operation plus literal source replacement.
AnyEdit = Annotated[Union[Create, SetParms, Expression, Snippet, Connect, Rename, ReplaceType,
    Position, Color, Comment, Flag, Delete, Unlock, AddControls, MoveControls, RenameFolder,
    BoxCreate, BoxUpdate, BoxMembers, BoxAction, ReplaceLiterals], Field(discriminator='op')]


def any_dictionaries(edits):
    return [TypeAdapter(AnyEdit).validate_python(edit).model_dump(exclude_unset=True, exclude_none=True)
            for edit in edits]


def dictionaries(edits):
    return [TypeAdapter(NetworkEdit).validate_python(edit).model_dump(exclude_unset=True, exclude_none=True)
            for edit in edits]
