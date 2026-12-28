"""Application Intermediate Representation (AIR) schema and models."""

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ConstructStatus(str, Enum):
    DETECTED = "detected"
    RESOLVED = "resolved"
    TRANSFORMED = "transformed"
    COMPILED = "compiled"
    TESTED = "tested"
    UNSUPPORTED = "unsupported"
    AMBIGUOUS = "ambiguous"


class SourceSpan(BaseModel):
    file_path: str
    start_line: int
    end_line: int
    start_col: Optional[int] = 1
    end_col: Optional[int] = 80


class SourceFileInfo(BaseModel):
    file_path: str
    relative_path: str
    file_type: str  # cobol, copybook, jcl, proc, bms, csd, ddl, dcl, dbd, psb, data, etc.
    size_bytes: int
    content_hash_sha256: str
    encoding: str = "utf-8"
    source_format: str = "fixed"  # fixed, free, variable
    provenance: str = "supplied"


class CobolCall(BaseModel):
    target_program: str
    call_type: str = "static"  # static | dynamic
    is_variable: bool = False
    variable_name: Optional[str] = None
    span: Optional[SourceSpan] = None


class CobolCopyReference(BaseModel):
    copybook_name: str
    replacing_items: List[Dict[str, str]] = Field(default_factory=list)
    span: Optional[SourceSpan] = None
    resolved_path: Optional[str] = None


class CobolFileSelect(BaseModel):
    file_name: str
    assign_target: str
    organization: str = "SEQUENTIAL"  # SEQUENTIAL, INDEXED, RELATIVE
    access_mode: str = "SEQUENTIAL"    # SEQUENTIAL, RANDOM, DYNAMIC
    record_key: Optional[str] = None
    alternate_keys: List[Dict[str, Any]] = Field(default_factory=list)
    file_status: Optional[str] = None
    span: Optional[SourceSpan] = None


class CobolProgram(BaseModel):
    program_id: str  # PROGRAM-ID as written in source
    source_file: str
    # Load-module name used for invocation (EXEC PGM/CALL/LINK/XCTL/CSD PROGRAM): member name.
    # AIR.programs is keyed by this name.
    member_name: Optional[str] = None
    is_cics: bool = False
    is_sql: bool = False
    is_dli: bool = False
    is_mq: bool = False
    calls: List[CobolCall] = Field(default_factory=list)
    copies: List[CobolCopyReference] = Field(default_factory=list)
    files: List[CobolFileSelect] = Field(default_factory=list)
    cics_commands: List[str] = Field(default_factory=list)
    sql_statements: List[str] = Field(default_factory=list)
    dli_calls: List[str] = Field(default_factory=list)
    mq_calls: List[str] = Field(default_factory=list)
    entry_point_type: str = "subroutine"  # batch_job_step | cics_transaction | subroutine | utility
    status: ConstructStatus = ConstructStatus.DETECTED


class Copybook(BaseModel):
    name: str
    source_file: str
    category: str = "general"  # general, bms_symbolic, dclgen, cics_system, mq_system, ims_pcb
    referenced_by_programs: List[str] = Field(default_factory=list)


class JclDdStatement(BaseModel):
    name: str
    dsn: Optional[str] = None
    disp: Optional[str] = None
    sysout: Optional[str] = None
    is_dummy: bool = False
    is_instream: bool = False
    instream_data: Optional[str] = None
    recfm: Optional[str] = None
    lrecl: Optional[int] = None
    space: Optional[str] = None
    # Runtime-resolved physical path (JES DD setup); not from JCL text
    path: Optional[str] = None


class JclStep(BaseModel):
    step_name: str
    exec_pgm: Optional[str] = None
    exec_proc: Optional[str] = None
    parm: Optional[str] = None
    cond: Optional[str] = None
    if_condition: Optional[str] = None
    dds: List[JclDdStatement] = Field(default_factory=list)
    is_utility: bool = False
    utility_name: Optional[str] = None
    symbolics: Dict[str, str] = Field(default_factory=dict)
    not_run_reason: Optional[str] = None


class JclJob(BaseModel):
    job_name: str
    source_file: str
    job_class: Optional[str] = None
    msgclass: Optional[str] = None
    steps: List[JclStep] = Field(default_factory=list)
    status: ConstructStatus = ConstructStatus.DETECTED
    symbolics: Dict[str, str] = Field(default_factory=dict)


class JclProc(BaseModel):
    proc_name: str
    source_file: str
    steps: List[JclStep] = Field(default_factory=list)
    defaults: Dict[str, str] = Field(default_factory=dict)


class CicsTransaction(BaseModel):
    trans_id: str
    program_name: str
    source_file: Optional[str] = None
    group: Optional[str] = None
    status: ConstructStatus = ConstructStatus.DETECTED


class CicsFileResource(BaseModel):
    file_name: str
    dsname: Optional[str] = None
    read: bool = True
    update: bool = True
    add: bool = True
    browse: bool = True
    delete: bool = True


class CicsTdQueueResource(BaseModel):
    queue_name: str
    queue_type: str = "EXTRA"  # EXTRA | INTRA
    ddname: Optional[str] = None
    is_internal_reader: bool = False


class CicsProgramResource(BaseModel):
    name: str
    group: Optional[str] = None
    language: Optional[str] = None
    transid: Optional[str] = None
    source_file: Optional[str] = None


class CicsDb2EntryResource(BaseModel):
    name: str
    group: Optional[str] = None
    plan: Optional[str] = None
    source_file: Optional[str] = None


class CicsDb2TranResource(BaseModel):
    name: str
    group: Optional[str] = None
    entry: Optional[str] = None
    transid: Optional[str] = None
    source_file: Optional[str] = None


class CicsLibraryResource(BaseModel):
    name: str
    group: Optional[str] = None
    dsname01: Optional[str] = None
    source_file: Optional[str] = None


class CicsGenericResource(BaseModel):
    """Generic CICS resource captured from CSD/CRB when no specific model is needed.

    This prevents discovery from silently dropping valid DEFINE resource types.
    """
    resource_type: str
    name: str
    group: Optional[str] = None
    source_file: Optional[str] = None


class BmsField(BaseModel):
    name: Optional[str] = None
    line: int
    column: int
    length: int
    initial_text: Optional[str] = None
    attr_skip: bool = False
    attr_prot: bool = False
    attr_num: bool = False
    attr_fset: bool = False
    attr_bright: bool = False
    attr_dark: bool = False
    color: Optional[str] = "DEFAULT"
    occurs: int = 1
    # BMS picture editing (DFHMDF PICIN/PICOUT). None means normal X(n) field.
    picin: Optional[str] = None
    picout: Optional[str] = None
    justify: Optional[str] = None  # LEFT/RIGHT (BMS JUSTIFY)
    # Offset of I/O data within each symbolic field block. OMF-generated
    # overlays use 3 (L+A then I/O); DSATTS X(2) use 5; CardDemo-style
    # L+F+FILLER(4)+I use 7.
    data_offset: int = 3
    # Bytes in the field block besides the data payload (block = overhead + length).
    # OMF overlay and DSATTS X(2) use 5; CardDemo FILLER X(4) uses 7.
    block_overhead: int = 5


class BmsMap(BaseModel):
    name: str
    lines: int = 24
    columns: int = 80
    fields: List[BmsField] = Field(default_factory=list)
    # True when metadata was derived from a symbolic DSECT only (no physical BMS).
    symbolic_only: bool = False
    # Per-field I/O data offset within the symbolic buffer block (see BmsField.data_offset).
    data_offset: int = 3
    # Default block overhead for pack/extract (see BmsField.block_overhead).
    block_overhead: int = 5
    # Extended attribute types included in symbolic map (DSATTS), e.g. COLOR/HILIGHT.
    dsatts: List[str] = Field(default_factory=list)
    # TIOAPFX for this map (YES/NO). None means not specified.
    tioapfx: Optional[bool] = None


class BmsMapSet(BaseModel):
    name: str
    source_file: str
    maps: List[BmsMap] = Field(default_factory=list)
    generated_copybook: Optional[str] = None
    # True when this mapset came from a symbolic copybook, not DFHMSD macros.
    symbolic_only: bool = False
    # BMS BASE= operand: symbolic maps overlay this storage area (e.g. DFHTIOA).
    base: Optional[str] = None
    # TIOAPFX default at mapset level (YES/NO). None means not specified.
    tioapfx: Optional[bool] = None
    # STORAGE operand (e.g. AUTO). Used for TIOAPFX defaulting.
    storage: Optional[str] = None
    # Diagnostics found while parsing/generating BMS (non-fatal).
    diagnostics: List[Dict[str, Any]] = Field(default_factory=list)


class DatasetDefinition(BaseModel):
    dsn: str
    organization: str  # KSDS, ESDS, RRDS, GDG_BASE, GDG_GENERATION, SEQUENTIAL, PDS
    record_format: str = "F"  # F, FB, V, VB
    lrecl: int = 80
    primary_key_offset: Optional[int] = 0
    primary_key_length: Optional[int] = 0
    alternate_indexes: List[Dict[str, Any]] = Field(default_factory=list)
    paths: List[str] = Field(default_factory=list)
    gdg_limit: Optional[int] = None
    current_generations: List[str] = Field(default_factory=list)


class Db2Table(BaseModel):
    table_name: str
    schema_name: str = ""
    source_ddl: Optional[str] = None
    columns: List[Dict[str, Any]] = Field(default_factory=list)
    primary_keys: List[str] = Field(default_factory=list)
    foreign_keys: List[Dict[str, Any]] = Field(default_factory=list)
    indexes: List[Dict[str, Any]] = Field(default_factory=list)


class ImsSegment(BaseModel):
    name: str
    parent_name: Optional[str] = None
    bytes_length: int
    seq_field_name: Optional[str] = None
    seq_field_start: Optional[int] = None
    seq_field_bytes: Optional[int] = None
    seq_field_type: Optional[str] = None  # P = Packed decimal, C = Character


class ImsDatabase(BaseModel):
    dbd_name: str
    source_file: str
    access_type: str = "HIDAM"  # HIDAM, GSAM, INDEX
    segments: List[ImsSegment] = Field(default_factory=list)
    secondary_index_dbd: Optional[str] = None


class ImsPsb(BaseModel):
    psb_name: str
    source_file: str
    pcbs: List[Dict[str, Any]] = Field(default_factory=list)


class MqQueue(BaseModel):
    queue_name: str
    queue_type: str = "QLOCAL"


class ExternalRoutine(BaseModel):
    name: str
    routine_type: str  # assembler, c_subroutine, language_environment, system_utility
    called_by_programs: List[str] = Field(default_factory=list)
    adapter_available: bool = True
    target_profile: str = "host-gnucobol"
    executor: str = ""  # e.g. native_adapter
    source_file: Optional[str] = None
    evidence: List[str] = Field(default_factory=list)
    contract: str = ""


class AIRModel(BaseModel):
    schema_version: str = "1.3.0"
    application_id: str = "application"
    source_root: str = "./app"
    source_files: Dict[str, SourceFileInfo] = Field(default_factory=dict)
    programs: Dict[str, CobolProgram] = Field(default_factory=dict)
    # PROGRAM-ID -> member names when one PROGRAM-ID appears in multiple members.
    duplicate_program_ids: Dict[str, List[str]] = Field(default_factory=dict)
    # Member name -> source files when same member exists in multiple folders.
    # First file in path order is kept in `programs`.
    duplicate_program_members: Dict[str, List[str]] = Field(default_factory=dict)
    copybooks: Dict[str, Copybook] = Field(default_factory=dict)
    jobs: Dict[str, JclJob] = Field(default_factory=dict)
    procs: Dict[str, JclProc] = Field(default_factory=dict)
    transactions: Dict[str, CicsTransaction] = Field(default_factory=dict)
    cics_files: Dict[str, CicsFileResource] = Field(default_factory=dict)
    cics_tdqueues: Dict[str, CicsTdQueueResource] = Field(default_factory=dict)
    cics_programs: Dict[str, CicsProgramResource] = Field(default_factory=dict)
    cics_db2entries: Dict[str, CicsDb2EntryResource] = Field(default_factory=dict)
    cics_db2trans: Dict[str, CicsDb2TranResource] = Field(default_factory=dict)
    cics_libraries: Dict[str, CicsLibraryResource] = Field(default_factory=dict)
    cics_resources: Dict[str, CicsGenericResource] = Field(default_factory=dict)
    mapsets: Dict[str, BmsMapSet] = Field(default_factory=dict)
    datasets: Dict[str, DatasetDefinition] = Field(default_factory=dict)
    db2_tables: Dict[str, Db2Table] = Field(default_factory=dict)
    ims_databases: Dict[str, ImsDatabase] = Field(default_factory=dict)
    ims_psbs: Dict[str, ImsPsb] = Field(default_factory=dict)
    mq_queues: Dict[str, MqQueue] = Field(default_factory=dict)
    external_routines: Dict[str, ExternalRoutine] = Field(default_factory=dict)

