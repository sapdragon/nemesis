from .exceptions import LexerError


class Token:
    def __init__(self, type, value, line, column):
        self.type = type
        self.value = value
        self.line = line
        self.column = column

    def __repr__(self):
        return f"Token({self.type}, {self.value}, line={self.line}, col={self.column})"


KEYWORDS = {'packet', 'import', 'type', 'enum'}
SYMBOLS = '{}[]<>:,=?'


class Lexer:
    def __init__(self, text):
        self.text = text
        self.pos = 0
        self.line = 1
        self.column = 1

    def tokenize(self):
        tokens = []
        while self.pos < len(self.text):
            ch = self.text[self.pos]

            if ch.isspace():
                self.advance()
            elif ch == '/' and self.pos + 1 < len(self.text):
                next_ch = self.text[self.pos + 1]
                if next_ch == '/':
                    self.skip_line_comment()
                elif next_ch == '*':
                    self.skip_block_comment()
                else:
                    self.error(f"Unexpected character: /")
            elif ch == '@':
                tokens.append(self.annotation())
            elif ch.isalpha() or ch == '_':
                tokens.append(self.identifier())
            elif ch.isdigit():
                tokens.append(self.number())
            elif ch == '"':
                tokens.append(self.string())
            elif ch in SYMBOLS:
                tokens.append(self.symbol())
            else:
                self.error(f"Unexpected character: {ch}")

        tokens.append(Token('EOF', None, self.line, self.column))
        return tokens

    def annotation(self):
        line, col = self.line, self.column
        self.advance()  # skip @
        if not (self.pos < len(self.text) and (self.text[self.pos].isalpha() or self.text[self.pos] == '_')):
            self.error("Expected annotation name after @")
        start = self.pos
        while self.pos < len(self.text) and (self.text[self.pos].isalnum() or self.text[self.pos] == '_'):
            self.advance()
        value = self.text[start:self.pos]
        return Token('ANNOTATION', value, line, col)

    def identifier(self):
        start = self.pos
        line, col = self.line, self.column
        while self.pos < len(self.text) and (self.text[self.pos].isalnum() or self.text[self.pos] == '_'):
            self.advance()
        value = self.text[start:self.pos]
        if value in KEYWORDS:
            return Token(value.upper(), value, line, col)
        return Token('IDENTIFIER', value, line, col)

    def number(self):
        start = self.pos
        line, col = self.line, self.column
        while self.pos < len(self.text) and self.text[self.pos].isdigit():
            self.advance()
        return Token('NUMBER', int(self.text[start:self.pos]), line, col)

    def string(self):
        line, col = self.line, self.column
        start = self.pos
        self.advance()  # skip opening quote
        while self.pos < len(self.text) and self.text[self.pos] != '"':
            if self.text[self.pos] == '\\':
                self.advance()
            self.advance()
        if self.pos >= len(self.text):
            self.error("Unterminated string")
        self.advance()  # skip closing quote
        return Token('STRING', self.text[start:self.pos], line, col)

    def symbol(self):
        ch = self.text[self.pos]
        line, col = self.line, self.column
        self.advance()
        return Token(ch, ch, line, col)

    def skip_line_comment(self):
        while self.pos < len(self.text) and self.text[self.pos] != '\n':
            self.advance()

    def skip_block_comment(self):
        self.advance(2)  # skip /*
        while self.pos < len(self.text) - 1:
            if self.text[self.pos] == '*' and self.text[self.pos + 1] == '/':
                self.advance(2)
                return
            self.advance()
        self.error("Unterminated block comment")

    def advance(self, count=1):
        for _ in range(count):
            if self.pos < len(self.text):
                if self.text[self.pos] == '\n':
                    self.line += 1
                    self.column = 1
                else:
                    self.column += 1
                self.pos += 1

    def error(self, message):
        raise LexerError(f"{message} at line {self.line}, column {self.column}")
