"""Shape table: canonical snippet -> primitive op + operand bindings.

Keys are `ir.canonical(ir.normalize(snippet))`. Bindings are (role, field):
  ("R", f)  register index taken from instruction field f
  ("K", f)  constant (string/number/bool) taken from field f
  ("T", f)  chunked pc target taken from field f
  ("N", f)  small integer taken from field f
  ("I", v)  literal value v

Branch ops are named for what they do when the branch is *taken*:
  BF_*  jump to T when the condition is false, else fall through
  BT_*  jump to T when the condition is true, else fall through
`pc+1` fall-through in the original is one instruction ahead in the chunked
array; in the IR it means "continue with the next chunk".

CALL bindings are (base register, top register, result count) where -1 means
"leave all results" (the multret forms).
"""
SHAPES = {
    # --- control flow -----------------------------------------------------
    "d=F3": ("JMP", [("T", 3)]),
    "if not $T d=d+k;else d=F3;end": ("BF_TRUTHY", [("R", 2), ("T", 3)]),
    "if $T d=d+o;else d=F3;end": ("BF_FALSY", [("R", 2), ("T", 3)]),
    "if(R2~=F4)then d=d+k;else d=F3;end": ("BF_NE_K", [("R", 2), ("K", 4), ("T", 3)]),
    "if(R2~=R4)then d=d+k;else d=F3;end": ("BF_NE_R", [("R", 2), ("R", 4), ("T", 3)]),
    "if(R2==F4)then d=d+k;else d=F3;end": ("BF_EQ_K", [("R", 2), ("K", 4), ("T", 3)]),
    "if(R2==R4)then d=d+k;else d=F3;end": ("BF_EQ_R", [("R", 2), ("R", 4), ("T", 3)]),
    "if(R2<=R4)then d=d+k;else d=F3;end": ("BF_LE_R", [("R", 2), ("R", 4), ("T", 3)]),
    "if(R2<R4)then d=F3;else d=d+k;end": ("BT_LT_R", [("R", 2), ("R", 4), ("T", 3)]),
    "if(R2<F4)then d=d+k;else d=F3;end": ("BF_LT_K", [("R", 2), ("K", 4), ("T", 3)]),
    "if(R2<F4)then d=F3;else d=d+k;end": ("BT_LT_K", [("R", 2), ("K", 4), ("T", 3)]),
    "if(F2<R4)then d=F3;else d=d+k;end": ("BT_LT_K", [("K", 2), ("R", 4), ("T", 3)]),
    "if(F2<R4)then d=d+k;else d=F3;end": ("BF_LT_K", [("K", 2), ("R", 4), ("T", 3)]),
    "if(R2<R4)then d=d+k;else d=F3;end": ("BF_LT_R", [("R", 2), ("R", 4), ("T", 3)]),

    # --- data movement ----------------------------------------------------
    "R2=R3;": ("MOVE", [("R", 2), ("R", 3)]),
    "R2=R3": ("MOVE", [("R", 2), ("R", 3)]),
    "R2=F3;": ("LOADK", [("R", 2), ("K", 3)]),
    "R2=F3": ("LOADK", [("R", 2), ("K", 3)]),
    "R2=(F3~=0)": ("BOOL", [("R", 2), ("K", 3)]),
    "R2=(F3~=0);": ("BOOL", [("R", 2), ("K", 3)]),
    "R2=(F3~=0);d=d+k": ("BOOL_SKIP", [("R", 2), ("K", 3)]),
    "R2={};": ("NEWTABLE", [("R", 2)]),
    "R2={}": ("NEWTABLE", [("R", 2)]),

    # --- table access -----------------------------------------------------
    "R2=R3[F4];": ("GETFIELD", [("R", 2), ("R", 3), ("K", 4)]),
    "R2=R3[F4]": ("GETFIELD", [("R", 2), ("R", 3), ("K", 4)]),
    "R2=R3[R4];": ("GETIDX", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=R3[R4]": ("GETIDX", [("R", 2), ("R", 3), ("R", 4)]),
    "R2[F3]=R4;": ("SETFIELD", [("R", 2), ("K", 3), ("R", 4)]),
    "R2[F3]=R4": ("SETFIELD", [("R", 2), ("K", 3), ("R", 4)]),
    "R2[F3]=F4;": ("SETFIELDK", [("R", 2), ("K", 3), ("K", 4)]),
    "R2[R3]=R4;": ("SETIDX", [("R", 2), ("R", 3), ("R", 4)]),
    "R2[R3]=R4": ("SETIDX", [("R", 2), ("R", 3), ("R", 4)]),

    # --- globals / upvalues ----------------------------------------------
    "R2=C[F3]": ("GETGLOBAL", [("R", 2), ("K", 3)]),
    "R2=C[F3];": ("GETGLOBAL", [("R", 2), ("K", 3)]),
    "C[F3]=R2": ("SETGLOBAL", [("K", 3), ("R", 2)]),
    "C[F3]=R2;": ("SETGLOBAL", [("K", 3), ("R", 2)]),
    "R2=S[F3]": ("GETUPVAL", [("R", 2), ("N", 3)]),
    "R2=S[F3];": ("GETUPVAL", [("R", 2), ("N", 3)]),
    "S[F3]=R2": ("SETUPVAL", [("N", 3), ("R", 2)]),
    "S[F3]=R2;": ("SETUPVAL", [("N", 3), ("R", 2)]),

    # --- calls ------------------------------------------------------------
    # l[A] = l[A](unpack(l, A+1, top))    -> one result
    "$T=$T[$T]=l[$T](N(l,$T+o,F3))": ("CALL", [("R", 2), ("N", 3), ("I", 1)]),
    "$T=$T[$T](N(l,$T+k,F3))": ("CALL", [("R", 2), ("N", 3), ("I", 0)]),
    "local d=$T[d](N(l,d+k,F3))": ("CALL", [("R", 2), ("N", 3), ("I", 0)]),
    "$T=$T[$T](l[$T+k])": ("CALL", [("R", 2), ("I", 0), ("I", 0)]),
    "$T=$T[$T]=l[$T](l[$T+k])": ("CALL", [("R", 2), ("I", 0), ("I", 1)]),
    "local e=$T[e](l[e+k])": ("CALL", [("R", 2), ("I", 0), ("I", 0)]),
    "local e=$T[e]=l[e]()": ("CALL", [("R", 2), ("I", 0), ("I", 1)]),
    "$T=$T[$T]=l[$T]()": ("CALL", [("R", 2), ("I", 0), ("I", 1)]),
    "R2();": ("CALL", [("R", 2), ("I", 0), ("I", 0)]),
    "R2()": ("CALL", [("R", 2), ("I", 0), ("I", 0)]),
    "local d=$T[d]=l[d](N(l,d+o,F3))": ("CALL", [("R", 2), ("N", 3), ("I", 1)]),
    "local e=$T[e]=l[e](l[e+k])": ("CALL", [("R", 2), ("I", 0), ("I", 1)]),

    # --- method call: l[A], l[A+1] = l[B][K], l[B] ------------------------
    "$T=F2;$T=R3;l[$T+1]=$T;l[$T]=$T[F4];": ("SELF", [("R", 2), ("R", 3), ("K", 4)]),
    "local d=F2;local o=R3;l[d+1]=o;l[d]=o[F4]": ("SELF", [("R", 2), ("R", 3), ("K", 4)]),

    # --- returns ----------------------------------------------------------
    "do return end": ("RETURN", [("I", 0)]),
    "do return $T": ("RETURN", [("R", 2), ("I", 1)]),
    "$T=F2;do return N(l,$T,j)end": ("RETURN_MULTI", [("R", 2)]),
    "do return R2();end;": ("TAILCALL", [("R", 2), ("I", 0)]),
    "$T=F2;do return l[$T](N(l,$T+1,F3))end;": ("TAILCALL", [("R", 2), ("N", 3)]),

    # --- arithmetic / misc ------------------------------------------------
    "R2=R3-R4": ("SUB", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=R3-R4;": ("SUB", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=R3/R4;": ("DIV", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=R3%R4": ("MOD", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=R3*F4;": ("MUL", [("R", 2), ("R", 3), ("K", 4)]),
    "R2=#R3;": ("LEN", [("R", 2), ("R", 3)]),
    "for e=F2,$T l[e]=nil;end": ("CLOSE", [("N", 2), ("N", 3)]),
    "for e=F2,$T l[e]=nil;end;": ("CLOSE", [("N", 2), ("N", 3)]),

    # --- closures ---------------------------------------------------------
    "R2=L(A[F3],nil,C)": ("CLOSURE", [("R", 2), ("N", 3), ("I", 0)]),

    # --- remaining arithmetic forms ---------------------------------------
    "R2=R3%F4;": ("MODK", [("R", 2), ("R", 3), ("K", 4)]),
    "R2=R3%F4": ("MODK", [("R", 2), ("R", 3), ("K", 4)]),
    "R2=R3/F4;": ("DIVK", [("R", 2), ("R", 3), ("K", 4)]),
    "R2=R3*R4;": ("MUL", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=R3*R4": ("MUL", [("R", 2), ("R", 3), ("R", 4)]),
    "R2=F3*R4;": ("MULK", [("R", 2), ("K", 3), ("R", 4)]),
    "R2=F3*R4": ("MULK", [("R", 2), ("K", 3), ("R", 4)]),
    "R2[R3]=F4": ("SETIDXK", [("R", 2), ("R", 3), ("K", 4)]),
    "if(R2<=R4)then d=F3;else d=d+k;end": ("BT_LE_R", [("R", 2), ("R", 4), ("T", 3)]),
    "$T=F2;do return N(l,$T,j)end;": ("RETURN_MULTI", [("R", 2)]),
    "$T=F2;$T=R3;l[$T+1]=$T;l[$T]=$T[F4]": ("SELF", [("R", 2), ("R", 3), ("K", 4)]),
    # call, then spill exactly e[4]-A+1 results back into the registers
    "$T=$T={l[$T](l[$T+1])};$T=0;for e=$T,$T $T=$T+o;l[e]=$T[$T];end":
        ("CALLFIXED", [("R", 2), ("N", 4)]),
    # call whose argument list ends at the current top register `j`
    "$T=$T[$T]=l[$T](N(l,$T+o,j))": ("CALLTOP", [("R", 2), ("I", 1)]),
    "$T=$T[$T](N(l,$T+k,j))": ("CALLTOP", [("R", 2), ("I", 0)]),
    "local e=$T[e]=l[e](N(l,e+o,j))": ("CALLTOP", [("R", 2), ("I", 1)]),
    "R2[F3]=F4": ("SETFIELDK", [("R", 2), ("K", 3), ("K", 4)]),
    # numeric for, spelled with the loop state loaded into temps first
    "$T=F2;$T=l[$T]$T=l[$T+2];if($T>0)then if($T>l[$T+1])then d=F3;else l[$T+3]=$T;end "
    "elseif($T<l[$T+1])then d=F3;else l[$T+3]=$T;end":
        ("FORLOOP", [("R", 2), ("T", 3)]),
    # MoonSec writes back into the instruction record through an {e, l} alias.
    # The write is self-consistent (same value), so it is inert; keep it verbatim.
    "$T={l,e};$T[k][$T[g][$T]]=$T[o][$T[g][$T]]+$T[k][$T[g][$T]];": ("RAW", []),
    "j={e,l};j[g][j[k][$T]]=j[g][j[o][$T]]+j[k][$T];": ("RAW", []),
    "local e={l,e};F1[F2[$T]]=F1[F2[$T]]+F1[F2[$T]]": ("RAW", []),
    "local e={e,l};F2[F1[$T]]=F2[F1[$T]]+F1[$T]": ("RAW", []),
}

# Variable-length handlers: op name -> field holding the extra entry count.
VARIABLE = {"CLOSURE": ("N", 4)}

# Snippet families that need a regex: see patterns.py.
from patterns import PATTERNS  # noqa: E402,F401
