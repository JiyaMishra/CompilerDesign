import sys

from parser import parser
from semantic import SemanticAnalyzer
from ir import IRGenerator
from codegen import CodeGenerator
from executor import Executor


def compile_bioscript(filename):

    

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

 

    print("\nGenerating Python code...")

    generator = CodeGenerator()

    generator.generate(ast)

    generator.save()

    print("Python code generated.")

   

    executor = Executor()

    executor.execute()


if __name__ == "__main__":

    if len(sys.argv) < 2:
        print("Usage:")
        print("  python main.py examples/sample.bio")
        print("  python main.py --prompt \"get the reverse complement of this gene and check its GC content\"")
        print("  python main.py --interactive")
        sys.exit(1)

    if sys.argv[1] in ("--prompt", "-p"):
        prompt_text = " ".join(sys.argv[2:]) if len(sys.argv) > 2 else input("Enter biological request: ")
        from auto_repair import AutoRepairEngine
        engine = AutoRepairEngine()
        result = engine.generate_and_repair(prompt_text)
        if result.success:
            engine.compile_and_execute(result)
        else:
            sys.exit(1)
    elif sys.argv[1] in ("--interactive", "-i"):
        from auto_repair import AutoRepairEngine
        engine = AutoRepairEngine()
        print("\nBioScript Natural Language Interface (Interactive)")
        print("Type 'exit' or 'quit' to quit.\n")
        while True:
            try:
                user_req = input("BioScript> ").strip()
                if not user_req or user_req.lower() in ("exit", "quit"):
                    break
                res = engine.generate_and_repair(user_req)
                if res.success:
                    engine.compile_and_execute(res)
            except (KeyboardInterrupt, EOFError):
                break
    else:
        compile_bioscript(sys.argv[1])