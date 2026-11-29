"""Pattern families for snippets that exact canonical keys cannot group.

Some handler bodies spell the same operation with different temporary names that
collide with the interpreter's own names (`S`, `C`, `N`, `m`, `g`), so they do not
collapse to one canonical key. Matched after `SHAPES`; first hit wins.

The patterns are deliberately loose: they are only used for the families below,
all of which are recognisable from a distinctive prefix or marker, and every hit
is still type-checked against the entry's field layout by build.py.
"""
PATTERNS = [
    # CLOSURE: create a closure over a child prototype and replay its upvalue
    # descriptors (label 228 = capture a register, otherwise capture an upvalue).
    (r"A\[F3\];.*R2=L\(", ("CLOSURE", [("R", 2), ("N", 3), ("N", 4)])),
    # the same without the upvalue dance
    (r"^R2=L\(A\[F3\],nil,C\)", ("CLOSURE", [("R", 2), ("N", 3), ("I", 0)])),

    # close every open upvalue at register >= A
    (r"for e=1,#m do", ("CLOSEUPVAL", [("N", 2)])),

    # l[A] = l[B] .. l[B+1] .. ... .. l[C]
    (r"l\[\$T\]for e=\$T\+1,.*\.\.l\[e\];end;R2=\$T",
     ("CONCAT", [("R", 2), ("N", 3), ("N", 4)])),

    # generic for: call the iterator, test the first result. The branch target
    # must stay the last binding: build.py rewrites the final argument.
    (r"^local n=F2;local \S+=F4;", ("TFORCALL", [("R", 2), ("N", 4), ("T", 3)])),

    # numeric for step, three spellings of the same arm
    (r"^local \S+=F2;local n=l\[o\+2\];local", ("FORLOOP", [("R", 2), ("T", 3)])),
    (r"k=l\[\$T\+2\];if\(k>0\)", ("FORLOOP", [("R", 2), ("T", 3)])),
    (r"l\[\$T\+2\];if\(\$T>0\)", ("FORLOOP", [("R", 2), ("T", 3)])),

    # call that leaves all results on the register stack
    (r"=y\(l\[", ("CALL", [("R", 2), ("N", 3), ("I", -1)])),

    (r"^R2=\(not R3\)", ("NOT", [("R", 2), ("R", 3)])),

    # SELF: l[A], l[A+1] = l[B][K], l[B]
    (r"^(?:\$T|S|C|N)=F2;(?:\$T|S|C|N)=R3;l\[", ("SELF", [("R", 2), ("R", 3), ("K", 4)])),

    # MoonSec writes back into the instruction record through an {e, l} alias.
    # The write is self-consistent, so it is inert; keep it verbatim rather than
    # pretending to understand it.
    (r"=\{l,e\};", ("RAW", [])),
]
