package com.codeoj.codeojbackendquestionservice.ai;

import java.util.ArrayList;
import java.util.List;

/** 9.3 结构化结果的规范化形态（字段顺序与 9.5 白名单一致）。 */
public class CanonicalResult {
    public String diagnosis;
    public int hintLevel;
    public String hint;
    public List<String> knowledgePoints = new ArrayList<>();
    public List<CanonicalCitation> citations = new ArrayList<>();
    public String followUpQuestion;
    public String limitations;
    public boolean retrievalDegraded;
    public boolean templateDegraded;

    public static class CanonicalCitation {
        public String documentId;
        public int documentVersion;
        public String chunkId;
        public String title;
    }
}