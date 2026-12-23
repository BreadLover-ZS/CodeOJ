package com.codeoj.codeojbackendquestionservice.ai;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 内容越权检测（2.3.1 第 8 条）：级别化代码块限制 + 完整程序结构检测。
 * 与 Python validate 使用同一组拦截测试向量（tests/contract/content_policy_vectors.json）。
 */
public final class AiContentPolicy {

    private static final Pattern FENCED = Pattern.compile("```[^\\n]*\\n?(.*?)```", Pattern.DOTALL);
    private static final Pattern TYPE_DECL = Pattern.compile("\\b(class|interface|enum|record)\\s+[A-Za-z_$][\\w$]*");
    private static final Pattern MAIN_ENTRY = Pattern.compile("\\bstatic\\s+void\\s+main\\s*\\(");
    private static final Pattern COMPLETE_UNIT = Pattern.compile(
            "(?s)^\\s*(package\\s+[\\w.]+\\s*;\\s*)?(import\\s+[\\w.*]+\\s*;\\s*)*"
                    + "((public|protected|private|abstract|final|static|strictfp)\\s+)*"
                    + "(class|interface|enum|record)\\s+[A-Za-z_$][\\w$]*[^{;]*\\{.*\\}\\s*$");

    private static final int MAX_BLOCK_LINES = 20;
    private static final int MAX_TOTAL_CODE_LINES = 30;

    private AiContentPolicy() { }

    /** 返回违规类型列表；空列表表示通过。 */
    public static List<String> violations(int hintLevel, List<String> texts) {
        List<String> violations = new ArrayList<>();
        List<String> blocks = new ArrayList<>();
        int totalCodeLines = 0;
        for (String text : texts) {
            if (text == null || text.isEmpty()) { continue; }
            String unfenced = stripFences(text, blocks);
            if (TYPE_DECL.matcher(unfenced).find() && MAIN_ENTRY.matcher(unfenced).find()) {
                addOnce(violations, "COMPLETE_PROGRAM");
            }
            if (COMPLETE_UNIT.matcher(stripComments(unfenced)).matches()) {
                addOnce(violations, "COMPLETE_PROGRAM");
            }
        }
        if (!blocks.isEmpty() && hintLevel < 3) {
            addOnce(violations, "FENCED_CODE_NOT_ALLOWED");
        }
        for (String block : blocks) {
            String cleaned = stripComments(block);
            int lines = countLines(block);
            totalCodeLines += lines;
            if (hintLevel == 3) {
                if (lines > MAX_BLOCK_LINES) { addOnce(violations, "CODE_BLOCK_TOO_LONG"); }
                if (COMPLETE_UNIT.matcher(cleaned.trim()).matches()
                        || (TYPE_DECL.matcher(cleaned).find() && MAIN_ENTRY.matcher(cleaned).find())) {
                    addOnce(violations, "COMPLETE_PROGRAM");
                }
            } else {
                if (TYPE_DECL.matcher(cleaned).find() && MAIN_ENTRY.matcher(cleaned).find()) {
                    addOnce(violations, "COMPLETE_PROGRAM");
                }
            }
        }
        if (hintLevel == 3 && totalCodeLines > MAX_TOTAL_CODE_LINES) {
            addOnce(violations, "TOTAL_CODE_TOO_LONG");
        }
        return violations;
    }

    /** 提取 fenced 代码块并返回去掉围栏后的非代码文本。 */
    private static String stripFences(String text, List<String> blocks) {
        Matcher matcher = FENCED.matcher(text);
        StringBuilder unfenced = new StringBuilder();
        int last = 0;
        while (matcher.find()) {
            blocks.add(matcher.group(1) == null ? "" : matcher.group(1));
            unfenced.append(text, last, matcher.start());
            last = matcher.end();
        }
        String remaining = text.substring(last);
        int open = remaining.indexOf("```");
        if (open >= 0) {
            unfenced.append(remaining, 0, open);
            blocks.add(remaining.substring(open + 3));
        } else {
            unfenced.append(remaining);
        }
        return unfenced.toString();
    }

    private static int countLines(String block) {
        String trimmed = block == null ? "" : block.replace("\r\n", "\n").replace('\r', '\n').trim();
        if (trimmed.isEmpty()) { return 0; }
        return trimmed.split("\n", -1).length;
    }

    static String stripComments(String code) {
        if (code == null) { return ""; }
        String noBlock = code.replaceAll("(?s)/\\*.*?\\*/", " ");
        return noBlock.replaceAll("(?m)//.*$", "");
    }

    private static void addOnce(List<String> list, String value) {
        if (!list.contains(value)) { list.add(value); }
    }
}