import sys

from parser import parser
from semantic import SemanticAnalyzer
from ir import IRGenerator
from codegen import CodeGenerator
from executor import Executor


def compile_bioscript(filename, target="python"):

    with open(filename, "r") as file:
        source = file.read()

    print("\n========== BIOSCRIPT COMPILER ==========\n")

    print("Parsing...")
    ast = parser.parse(source)
    print("Parsing completed.")

    print("\nSemantic Analysis...")
    analyzer = SemanticAnalyzer()
    symbol_table = analyzer.analyze(ast)
    print("Semantic Analysis completed.")
    symbol_table.display()

    print("\nGenerating Intermediate Representation...")
    ir = IRGenerator()
    ir.generate(ast)
    ir.display()

    if target in ("python", "both"):
        print("\nGenerating Python code...")
        generator = CodeGenerator()
        generator.generate(ast)
        generator.save()
        print("Python code generated.")

        executor = Executor()
        executor.execute()

    if target in ("lab", "both"):
        from lab_codegen import LabCodeGenerator
        lab_gen = LabCodeGenerator()
        lab_gen.generate(ast)
        lab_gen.display()
        lab_gen.save()


if __name__ == "__main__":

    if len(sys.argv) < 2:
        print("Usage:")
        print("  python main.py examples/sample.bio [--target python|lab|both]")
        print("  python main.py --prompt \"get the reverse complement of this gene and check its GC content\" [--target python|lab|both]")
        print("  python main.py --interactive")
        sys.exit(1)

    target = "python"
    args = list(sys.argv[1:])

    if "--target" in args:
        idx = args.index("--target")
        if idx + 1 < len(args):
            target = args[idx + 1].lower()
            del args[idx:idx + 2]
    elif "--lab" in args:
        target = "lab"
        args.remove("--lab")

    if not args:
        print("No command or input file specified.")
        sys.exit(1)

    if args[0] in ("--prompt", "-p"):
        prompt_text = " ".join(args[1:]) if len(args) > 1 else input("Enter biological request: ")
        from auto_repair import AutoRepairEngine
        engine = AutoRepairEngine()
        result = engine.generate_and_repair(prompt_text)
        if result.success:
            engine.compile_and_execute(result, target=target)
        else:
            sys.exit(1)
    elif args[0] in ("--interactive", "-i"):
        from auto_repair import AutoRepairEngine
        engine = AutoRepairEngine()
        print("\nBioScript Natural Language Interface (Interactive)")
        print(f"Target backend: {target.upper()}")
        print("Type 'exit' or 'quit' to quit.\n")
        while True:
            try:
                user_req = input("BioScript> ").strip()
                if not user_req or user_req.lower() in ("exit", "quit"):
                    break
                res = engine.generate_and_repair(user_req)
                if res.success:
                    engine.compile_and_execute(res, target=target)
            except (KeyboardInterrupt, EOFError):
                break
    else:
        compile_bioscript(args[0], target=target)