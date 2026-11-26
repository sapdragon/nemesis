from .ast_nodes import ASTNode


def print_ast(node, indent=0):
    print('  ' * indent + type(node).__name__)
    for name in node.__dataclass_fields__:
        value = getattr(node, name)
        if isinstance(value, list):
            print('  ' * (indent + 1) + f"{name}:")
            for item in value:
                if isinstance(item, ASTNode):
                    print_ast(item, indent + 2)
                else:
                    print('  ' * (indent + 2) + str(item))
        elif isinstance(value, ASTNode):
            print('  ' * (indent + 1) + f"{name}:")
            print_ast(value, indent + 2)
        else:
            print('  ' * (indent + 1) + f"{name}: {value}")
