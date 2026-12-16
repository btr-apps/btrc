"""Jump IR invariants, sequence flow and strict C11 emission."""

import subprocess

import pytest

from src.compiler.python.backend.c_emitter import CEmitter
from src.compiler.python.ir.nodes import (
    CType,
    IRBinOp,
    IRBlock,
    IRCall,
    IRCase,
    IRCommaExpr,
    IRCxxExceptionBoundary,
    IRExprStmt,
    IRFunctionDef,
    IRGoto,
    IRGpuFunction,
    IRGpuModule,
    IRGpuType,
    IRIf,
    IRLabel,
    IRLineMarker,
    IRLiteral,
    IRModule,
    IRObjectiveCAutoreleasePool,
    IRObjectiveCBlock,
    IRObjectiveCExceptionBoundary,
    IRReturn,
    IRStatementSequence,
    IRStmtExpr,
    IRSwitch,
    IRVar,
    IRVarDecl,
)
from src.compiler.python.ir.verifier import IRVerifier
from tests.harness.toolchains import C_COMPILE_TIMEOUT, RUN_TIMEOUT, configured_c_compiler, requires_host_c_compiler


def _module(statements, *, language="c", realtime=False):
    return IRModule(
        language=language,
        function_defs=[
            IRFunctionDef(
                name="main",
                return_type=CType("int"),
                body=IRBlock(stmts=statements),
                is_realtime=realtime,
            )
        ],
    )


@pytest.mark.parametrize(
    "statements, expected",
    [
        ([IRGoto("done")], False),
        ([IRGoto("done"), IRLabel("done")], True),
        ([IRReturn(), IRLabel("done"), IRLineMarker(file="a.btrc", line=1)], True),
        ([IRGoto("done"), IRLabel("done"), IRReturn()], False),
        ([IRLabel("again"), IRGoto("again")], False),
        ([IRBlock(stmts=[IRGoto("done")]), IRLabel("done")], True),
        (
            [
                IRIf(
                    condition=IRLiteral("1"),
                    then_block=IRBlock(stmts=[IRGoto("done")]),
                    else_block=IRBlock(stmts=[IRReturn()]),
                )
            ],
            False,
        ),
        # A never-returning call ends its statement wherever it is evaluated:
        # as the statement, an initializer, a comma element, or the result of
        # a statement expression. btrcc's predicate is the same rule.
        ([IRExprStmt(expr=IRCall("abort", [], never_returns=True))], False),
        ([IRExprStmt(expr=IRCall("puts", [IRCall("abort", [], never_returns=True)]))], True),
        ([IRVarDecl(c_type=CType("int"), name="x", init=IRCall("fail", [], never_returns=True))], False),
        ([IRVarDecl(c_type=CType("int"), name="x", init=IRLiteral("0"))], True),
        ([IRVarDecl(c_type=CType("int"), name="x")], True),
        (
            [
                IRExprStmt(
                    expr=IRCommaExpr(expressions=[IRLiteral("0"), IRCall("abort", [], never_returns=True)]),
                )
            ],
            False,
        ),
        (
            [
                IRExprStmt(
                    expr=IRCommaExpr(expressions=[IRCall("abort", [], never_returns=True), IRLiteral("0")]),
                )
            ],
            False,
        ),
        ([IRExprStmt(expr=IRCommaExpr(expressions=[IRLiteral("0"), IRLiteral("1")]))], True),
        (
            [
                IRVarDecl(
                    c_type=CType("int"),
                    name="x",
                    init=IRStmtExpr(stmts=[], result=IRCall("abort", [], never_returns=True)),
                )
            ],
            False,
        ),
        (
            [
                IRExprStmt(
                    expr=IRStmtExpr(
                        stmts=[IRExprStmt(expr=IRCall("abort", [], never_returns=True))],
                        result=IRLiteral("0"),
                    )
                )
            ],
            False,
        ),
        ([IRExprStmt(expr=IRStmtExpr(stmts=[], result=IRLiteral("0")))], True),
    ],
)
def test_jump_sequence_fallthrough(statements, expected):
    assert IRStatementSequence(statements).may_fall_through() is expected


@pytest.mark.parametrize(
    "statements, diagnostic",
    [
        ([IRGoto("missing")], "has no label"),
        ([IRLabel("unused")], "has no goto"),
        ([IRLabel("z_first"), IRLabel("a_second")], "IR label 'z_first' has no goto in this function"),
        ([IRGoto("x"), IRLabel("x"), IRLabel("x")], "Duplicate IR label"),
        ([IRGoto("inner"), IRBlock(stmts=[IRLabel("inner")])], "nested statement list"),
        ([IRBlock(stmts=[IRGoto("other")]), IRBlock(stmts=[IRLabel("other")])], "nested statement list"),
        (
            [IRExprStmt(expr=IRStmtExpr(stmts=[IRGoto("out")], result=IRLiteral("0"))), IRLabel("out")],
            "statement expression",
        ),
    ],
)
def test_malformed_jump_ir_is_rejected(statements, diagnostic):
    with pytest.raises(ValueError, match=diagnostic):
        IRVerifier(_module(statements)).validate()


@pytest.mark.parametrize(
    "boundary, language",
    [
        (lambda body: IRObjectiveCAutoreleasePool(body=body), "objective-c"),
        (lambda body: IRObjectiveCExceptionBoundary(body=body, failure=IRBlock()), "objective-c"),
        (lambda body: IRCxxExceptionBoundary(body=body, failure=IRBlock()), "c++"),
    ],
)
def test_jump_cannot_leave_native_protected_region(boundary, language):
    module = _module([boundary(IRBlock(stmts=[IRGoto("out")])), IRLabel("out")], language=language)
    with pytest.raises(ValueError, match="exception or autorelease"):
        IRVerifier(module).validate()


def test_control_names_are_local_to_each_native_scope():
    pool = IRObjectiveCAutoreleasePool(IRBlock())
    arm = IRBlock(stmts=[pool, IRBlock(stmts=[IRGoto("done")]), IRLabel("done")])
    boundary = IRObjectiveCExceptionBoundary(arm, IRBlock())
    closure = IRObjectiveCBlock(CType("void"), [], IRBlock(stmts=[IRGoto("done"), IRLabel("done")]))
    module = _module([boundary, IRExprStmt(closure)], language="objective-c")
    IRVerifier(module).validate()

    pool.body.stmts.append(IRGoto("done"))
    with pytest.raises(ValueError, match="IR goto 'done' crosses an exception or autorelease boundary"):
        IRVerifier(module).validate()
    pool.body.stmts.clear()

    closure.body.stmts = [IRExprStmt(IRCall("callee", [], unwind="done"))]
    with pytest.raises(ValueError, match="IR call unwind 'done' has no label in this function"):
        IRVerifier(module).validate()
    closure.body.stmts = [IRGoto("inner"), IRLabel("inner")]
    module.function_defs[0].error_exit = "inner"
    with pytest.raises(ValueError, match="IR error exit 'inner' has no label in function 'main'"):
        IRVerifier(module).validate()


def test_control_flow_errors_follow_body_order_then_error_return_order():
    invoke = IRExprStmt(IRCall("callee", [], unwind="missing"))
    module = _module([invoke], language="c++")
    boundary = IRCxxExceptionBoundary(
        IRBlock(stmts=[IRGoto("body_first")]),
        IRBlock(stmts=[IRGoto("failure")]),
        IRBlock(stmts=[IRGoto("allocation")]),
    )
    module.function_defs.append(IRFunctionDef("other", CType("void"), body=IRBlock(stmts=[boundary])))
    with pytest.raises(ValueError, match="IR goto 'body_first' has no label in this function"):
        IRVerifier(module).validate()
    module.function_defs.pop()
    with pytest.raises(ValueError, match="IR call unwind 'missing' has no label in function 'main'"):
        IRVerifier(module).validate()


def test_jump_within_conditional_branch_and_out_of_plain_block_is_valid():
    body = IRBlock(stmts=[IRBlock(stmts=[IRGoto("done")]), IRLabel("done"), IRReturn(IRLiteral("0"))])
    IRVerifier(_module([IRIf(condition=IRVar("condition"), then_block=body)])).validate()


def test_jump_validation_handles_a_deep_operand_in_the_same_function():
    expression = IRLiteral("1")
    for _ in range(2000):
        expression = IRBinOp(left=IRLiteral("1"), op="+", right=expression)
    module = _module([IRGoto("done"), IRLabel("done"), IRReturn(expression)])
    IRVerifier(module).validate()


def test_jump_cannot_enter_another_switch_case():
    switch = IRSwitch(
        value=IRLiteral("0"),
        cases=[IRCase(value=IRLiteral("0"), body=[IRGoto("other")]), IRCase(body=[IRLabel("other")])],
    )
    with pytest.raises(ValueError, match="nested statement list"):
        IRVerifier(_module([switch])).validate()


def test_gpu_shader_cannot_contain_jump_ir():
    module = _module([])
    module.gpu_module = IRGpuModule(
        functions=[IRGpuFunction(name="kernel", return_type=IRGpuType(), instructions=[IRGoto("x"), IRLabel("x")])]
    )
    with pytest.raises(ValueError, match="invalid GPU instruction"):
        IRVerifier(module).validate()


def test_labels_are_local_to_each_function():
    module = _module([IRGoto("done"), IRLabel("done"), IRReturn(IRLiteral("0"))])
    module.function_defs.append(
        IRFunctionDef(name="other", return_type=CType("void"), body=IRBlock(stmts=[IRGoto("done"), IRLabel("done")]))
    )
    IRVerifier(module).validate()


def test_realtime_ir_refuses_backward_jump_and_accepts_forward_jump():
    with pytest.raises(ValueError, match="backward goto"):
        IRVerifier.prove_realtime_within(_module([IRLabel("again"), IRGoto("again")]), ["main"], [()])
    assert IRVerifier.prove_realtime_within(_module([IRGoto("done"), IRLabel("done")]), ["main"], [()]) == []


def test_label_emission_is_a_c11_statement_and_keeps_fallthrough_comment():
    text = CEmitter().emit(_module([IRGoto("done"), IRLabel("done", falls_through=True), IRReturn(IRLiteral("0"))]))
    assert "goto done;" in text
    assert "/* fall through */\n    done: ;" in text


@requires_host_c_compiler
def test_emitted_forward_jump_compiles_and_runs_as_strict_c11(tmp_path):
    text = CEmitter().emit(_module([IRGoto("done"), IRLabel("done"), IRReturn(IRLiteral("0"))]))
    source = tmp_path / "jump.c"
    binary = tmp_path / "jump"
    source.write_text(text)
    subprocess.run(
        [
            *configured_c_compiler(),
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=RUN_TIMEOUT)
