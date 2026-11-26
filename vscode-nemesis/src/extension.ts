import * as vscode from 'vscode';
import * as cp from 'child_process';
import * as path from 'path';
import * as fs from 'fs';

// ── Primitive types ──

const PRIMITIVE_TYPES = [
    'u8', 'u16', 'u32', 'u64',
    'i8', 'i16', 'i32', 'i64',
    'f32', 'f64', 'bool', 'string',
];

const ANNOTATIONS = ['client', 'server', 'both', 'internal'];

const KEYWORDS = ['packet', 'enum', 'type', 'import'];

const TYPE_DOCS: Record<string, string> = {
    u8:  'Unsigned 8-bit integer (0..255)',
    u16: 'Unsigned 16-bit integer (0..65535)',
    u32: 'Unsigned 32-bit integer',
    u64: 'Unsigned 64-bit integer',
    i8:  'Signed 8-bit integer (-128..127)',
    i16: 'Signed 16-bit integer',
    i32: 'Signed 32-bit integer',
    i64: 'Signed 64-bit integer',
    f32: 'IEEE 754 single-precision float',
    f64: 'IEEE 754 double-precision float',
    bool: 'Boolean (true/false), serialized as 1 byte',
    string: 'Length-prefixed UTF-8 string (4-byte LE length + data)',
};

const ANNOTATION_DOCS: Record<string, string> = {
    client:   'Packet sent by client, received by server. Codegen: client gets write(), server gets read().',
    server:   'Packet sent by server, received by client. Codegen: server gets write(), client gets read().',
    both:     'Packet sent by both sides (e.g. heartbeat). Both get write() and read().',
    internal: 'Internal-only packet: used as nested type. No opcode, no field shuffle, no dispatch entry.',
};

// ── Symbol extraction (lightweight regex parse) ──

interface NsSymbol {
    name: string;
    kind: 'packet' | 'enum' | 'type';
    line: number;
    detail: string;
    fields?: string[];
    parent?: string;
    direction?: string;
    genericParams?: string[];
}

function extractSymbols(text: string, filePath?: string, visited?: Set<string>): NsSymbol[] {
    const symbols: NsSymbol[] = [];
    const lines = text.split('\n');
    let currentDirection = '';

    // Track visited files to prevent circular imports
    if (!visited) visited = new Set();
    if (filePath) {
        const resolved = path.resolve(filePath);
        if (visited.has(resolved)) return symbols;
        visited.add(resolved);
    }

    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];

        // Import — recursively extract symbols from imported file
        const importMatch = line.match(/^\s*import\s+"([^"]+)"/);
        if (importMatch && filePath) {
            const importPath = path.resolve(path.dirname(filePath), importMatch[1]);
            try {
                const importedText = fs.readFileSync(importPath, 'utf-8');
                const importedSymbols = extractSymbols(importedText, importPath, visited);
                // Mark imported symbols
                for (const sym of importedSymbols) {
                    sym.detail = `(imported) ${sym.detail}`;
                    symbols.push(sym);
                }
            } catch {
                // File not found — ignore, diagnostics will catch it
            }
            continue;
        }

        // Track annotations
        const annMatch = line.match(/^\s*@(client|server|both|internal)\s*$/);
        if (annMatch) {
            currentDirection = annMatch[1];
            continue;
        }

        // Packet
        const pktMatch = line.match(/^\s*packet\s+(\w+)\s*(?:<([^>]+)>)?\s*(?::\s*(\w+))?\s*\{?\s*$/);
        if (pktMatch) {
            const fields: string[] = [];
            for (let j = i + 1; j < lines.length; j++) {
                if (lines[j].match(/^\s*\}/)) break;
                const fieldMatch = lines[j].match(/^\s*(\w+)\s*:\s*(\??\[?\]?\w+)/);
                if (fieldMatch) {
                    fields.push(`${fieldMatch[1]}: ${fieldMatch[2]}`);
                }
            }
            const generics = pktMatch[2] ? pktMatch[2].split(',').map(s => s.trim()) : undefined;
            symbols.push({
                name: pktMatch[1],
                kind: 'packet',
                line: i,
                detail: `packet ${pktMatch[1]}${generics ? '<' + generics.join(', ') + '>' : ''}${pktMatch[3] ? ' : ' + pktMatch[3] : ''}`,
                fields,
                parent: pktMatch[3] || undefined,
                direction: currentDirection || 'both',
                genericParams: generics,
            });
            currentDirection = '';
            continue;
        }

        // Enum
        const enumMatch = line.match(/^\s*enum\s+(\w+)\s*:\s*(\w+)/);
        if (enumMatch) {
            const values: string[] = [];
            for (let j = i + 1; j < lines.length; j++) {
                if (lines[j].match(/^\s*\}/)) break;
                const valMatch = lines[j].match(/^\s*(\w+)\s*(?:=\s*(\d+))?\s*,?\s*$/);
                if (valMatch) {
                    values.push(valMatch[2] ? `${valMatch[1]} = ${valMatch[2]}` : valMatch[1]);
                }
            }
            symbols.push({
                name: enumMatch[1],
                kind: 'enum',
                line: i,
                detail: `enum ${enumMatch[1]} : ${enumMatch[2]} { ${values.join(', ')} }`,
                fields: values,
            });
            currentDirection = '';
            continue;
        }

        // Type alias
        const typeMatch = line.match(/^\s*type\s+(\w+)\s*=\s*(\w+)/);
        if (typeMatch) {
            symbols.push({
                name: typeMatch[1],
                kind: 'type',
                line: i,
                detail: `type ${typeMatch[1]} = ${typeMatch[2]}`,
            });
            currentDirection = '';
            continue;
        }

        // Reset direction if line is not an annotation and not empty
        if (line.trim() && !annMatch) {
            currentDirection = '';
        }
    }
    return symbols;
}

// ── Completion Provider ──

class NemesisCompletionProvider implements vscode.CompletionItemProvider {
    provideCompletionItems(
        document: vscode.TextDocument,
        position: vscode.Position,
    ): vscode.CompletionItem[] {
        const lineText = document.lineAt(position).text;
        const textBefore = lineText.substring(0, position.character);
        const items: vscode.CompletionItem[] = [];

        // After @, suggest annotations
        if (textBefore.match(/@\w*$/)) {
            for (const ann of ANNOTATIONS) {
                const item = new vscode.CompletionItem(ann, vscode.CompletionItemKind.Keyword);
                item.detail = ANNOTATION_DOCS[ann];
                item.insertText = ann;
                items.push(item);
            }
            return items;
        }

        // After ':', suggest types
        if (textBefore.match(/:\s*\??\s*\w*$/) || textBefore.match(/=\s*\w*$/)) {
            // Primitive types
            for (const t of PRIMITIVE_TYPES) {
                const item = new vscode.CompletionItem(t, vscode.CompletionItemKind.TypeParameter);
                item.detail = TYPE_DOCS[t];
                items.push(item);
            }

            // User-defined types from document
            const symbols = extractSymbols(document.getText(), document.uri.fsPath);
            for (const sym of symbols) {
                const kind = sym.kind === 'packet' ? vscode.CompletionItemKind.Struct
                           : sym.kind === 'enum' ? vscode.CompletionItemKind.Enum
                           : vscode.CompletionItemKind.TypeParameter;
                const item = new vscode.CompletionItem(sym.name, kind);
                item.detail = sym.detail;
                items.push(item);
            }
            return items;
        }

        // At start of line or after empty line, suggest keywords + annotations
        if (textBefore.match(/^\s*\w*$/)) {
            for (const kw of KEYWORDS) {
                const item = new vscode.CompletionItem(kw, vscode.CompletionItemKind.Keyword);
                items.push(item);
            }
            items.push(new vscode.CompletionItem('@', vscode.CompletionItemKind.Keyword));

            // Also suggest types for field declarations inside packets
            const symbols = extractSymbols(document.getText(), document.uri.fsPath);
            for (const sym of symbols) {
                const kind = sym.kind === 'packet' ? vscode.CompletionItemKind.Struct
                           : sym.kind === 'enum' ? vscode.CompletionItemKind.Enum
                           : vscode.CompletionItemKind.TypeParameter;
                items.push(new vscode.CompletionItem(sym.name, kind));
            }
        }

        return items;
    }
}

// ── Hover Provider ──

class NemesisHoverProvider implements vscode.HoverProvider {
    provideHover(
        document: vscode.TextDocument,
        position: vscode.Position,
    ): vscode.Hover | null {
        const range = document.getWordRangeAtPosition(position);
        if (!range) return null;
        const word = document.getText(range);

        // Check primitive types
        if (word in TYPE_DOCS) {
            return new vscode.Hover(
                new vscode.MarkdownString(`**${word}** \u2014 ${TYPE_DOCS[word]}`),
                range,
            );
        }

        // Check annotations (word after @)
        const lineText = document.lineAt(position).text;
        const charBefore = position.character > 0 ? lineText[position.character - 1] : '';
        if (charBefore === '@' || lineText.match(new RegExp(`@${word}\\b`))) {
            if (word in ANNOTATION_DOCS) {
                return new vscode.Hover(
                    new vscode.MarkdownString(`**@${word}** \u2014 ${ANNOTATION_DOCS[word]}`),
                    range,
                );
            }
        }

        // Check user-defined types
        const symbols = extractSymbols(document.getText(), document.uri.fsPath);
        const sym = symbols.find(s => s.name === word);
        if (sym) {
            const md = new vscode.MarkdownString();
            md.appendCodeblock(sym.detail, 'nemesis');
            if (sym.direction) {
                md.appendMarkdown(`\n\nDirection: **@${sym.direction}**`);
            }
            if (sym.fields && sym.fields.length > 0) {
                md.appendMarkdown('\n\nFields:\n');
                for (const f of sym.fields) {
                    md.appendMarkdown(`- \`${f}\`\n`);
                }
            }
            return new vscode.Hover(md, range);
        }

        return null;
    }
}

// ── Document Symbol Provider (outline) ──

class NemesisDocumentSymbolProvider implements vscode.DocumentSymbolProvider {
    provideDocumentSymbols(document: vscode.TextDocument): vscode.DocumentSymbol[] {
        const symbols = extractSymbols(document.getText(), document.uri.fsPath);
        return symbols.map(sym => {
            const kind = sym.kind === 'packet' ? vscode.SymbolKind.Struct
                       : sym.kind === 'enum' ? vscode.SymbolKind.Enum
                       : vscode.SymbolKind.TypeParameter;
            const range = document.lineAt(sym.line).range;
            const ds = new vscode.DocumentSymbol(sym.name, sym.detail, kind, range, range);
            return ds;
        });
    }
}

// ── Diagnostics (calls Python parser) ──

class NemesisDiagnostics {
    private diagnosticCollection: vscode.DiagnosticCollection;
    private debounceTimer: NodeJS.Timeout | undefined;

    constructor() {
        this.diagnosticCollection = vscode.languages.createDiagnosticCollection('nemesis');
    }

    dispose() {
        this.diagnosticCollection.dispose();
    }

    scheduleLint(document: vscode.TextDocument) {
        const config = vscode.workspace.getConfiguration('nemesis');
        if (!config.get<boolean>('enableDiagnostics', true)) return;

        if (this.debounceTimer) clearTimeout(this.debounceTimer);
        this.debounceTimer = setTimeout(() => this.lint(document), 500);
    }

    clear(uri: vscode.Uri) {
        this.diagnosticCollection.delete(uri);
    }

    private lint(document: vscode.TextDocument) {
        if (document.languageId !== 'nemesis') return;

        const config = vscode.workspace.getConfiguration('nemesis');
        const pythonPath = config.get<string>('pythonPath', 'python');

        // Find the codegen dir (look for nemesis_parser/ relative to the file or in settings)
        let parserDir = config.get<string>('parserPath', '');
        if (!parserDir) {
            // Try to find it relative to the workspace
            const workspaceFolders = vscode.workspace.workspaceFolders;
            if (workspaceFolders) {
                for (const folder of workspaceFolders) {
                    const candidate = path.join(folder.uri.fsPath, 'codegen');
                    parserDir = candidate;
                    break;
                }
            }
        }

        if (!parserDir) return;

        // Run a quick parse check via Python
        const script = `
import sys
sys.path.insert(0, ${JSON.stringify(parserDir)})
try:
    from nemesis_parser.lexer import Lexer
    from nemesis_parser.parser import Parser
    code = open(${JSON.stringify(document.uri.fsPath)}, 'r').read()
    tokens = Lexer(code).tokenize()
    Parser(tokens, ${JSON.stringify(document.uri.fsPath)}).parse()
    print("OK")
except Exception as e:
    print(f"ERROR:{e}")
`;

        cp.exec(`${pythonPath} -c "${script.replace(/"/g, '\\"').replace(/\n/g, ';')}"`,
            { timeout: 5000 },
            (err, stdout, stderr) => {
                const diagnostics: vscode.Diagnostic[] = [];
                const output = (stdout || '').trim();

                if (output.startsWith('ERROR:')) {
                    const msg = output.substring(6);
                    // Try to extract line/column: "... at line N, column M"
                    const locMatch = msg.match(/at line (\d+), column (\d+)/);
                    let line = 0;
                    let col = 0;
                    if (locMatch) {
                        line = Math.max(0, parseInt(locMatch[1]) - 1);
                        col = Math.max(0, parseInt(locMatch[2]) - 1);
                    }
                    const range = new vscode.Range(line, col, line, document.lineAt(Math.min(line, document.lineCount - 1)).text.length);
                    diagnostics.push(new vscode.Diagnostic(range, msg, vscode.DiagnosticSeverity.Error));
                }

                this.diagnosticCollection.set(document.uri, diagnostics);
            }
        );
    }
}

// ── Activate ──

export function activate(context: vscode.ExtensionContext) {
    const selector: vscode.DocumentSelector = { language: 'nemesis', scheme: 'file' };

    // Completions
    context.subscriptions.push(
        vscode.languages.registerCompletionItemProvider(selector, new NemesisCompletionProvider(), '@', ':', '?', ' ')
    );

    // Hover
    context.subscriptions.push(
        vscode.languages.registerHoverProvider(selector, new NemesisHoverProvider())
    );

    // Document symbols (outline)
    context.subscriptions.push(
        vscode.languages.registerDocumentSymbolProvider(selector, new NemesisDocumentSymbolProvider())
    );

    // Diagnostics
    const diagnostics = new NemesisDiagnostics();
    context.subscriptions.push(diagnostics);

    // Lint on open and save
    context.subscriptions.push(
        vscode.workspace.onDidOpenTextDocument(doc => {
            if (doc.languageId === 'nemesis') diagnostics.scheduleLint(doc);
        }),
        vscode.workspace.onDidSaveTextDocument(doc => {
            if (doc.languageId === 'nemesis') diagnostics.scheduleLint(doc);
        }),
        vscode.workspace.onDidChangeTextDocument(e => {
            if (e.document.languageId === 'nemesis') diagnostics.scheduleLint(e.document);
        }),
        vscode.workspace.onDidCloseTextDocument(doc => {
            diagnostics.clear(doc.uri);
        }),
    );

    // Lint already open documents
    for (const doc of vscode.workspace.textDocuments) {
        if (doc.languageId === 'nemesis') diagnostics.scheduleLint(doc);
    }
}

export function deactivate() {}
