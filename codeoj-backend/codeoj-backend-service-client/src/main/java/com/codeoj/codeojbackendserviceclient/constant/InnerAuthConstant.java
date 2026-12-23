package com.codeoj.codeojbackendserviceclient.constant;

/**
 * 内部接口鉴权常量
 *
 * <p>内部接口（/inner/**）仅允许服务间调用，不能暴露给前端或外部直连。
 * 判题等既有内部链路使用共享密钥 {@link #X_INNER_SECRET}；
 * AI 服务使用独立凭据 {@link #X_AI_INNER_SECRET}，两套凭据互不通用。
 */
public interface InnerAuthConstant {

    /**
     * 内部调用鉴权请求头名称
     */
    String X_INNER_SECRET = "X-Inner-Secret";

    /**
     * 内部鉴权密钥配置项（生产环境务必通过环境变量 INNER_AUTH_SECRET 覆盖）
     */
    String INNER_AUTH_SECRET_KEY = "codeoj.inner-auth-secret";

    /**
     * 默认密钥（仅用于本地开发，生产环境必须覆盖）
     */
    String DEFAULT_INNER_AUTH_SECRET = "codeoj-default-inner-secret";

    /**
     * AI 服务专属内部凭据请求头
     */
    String X_AI_INNER_SECRET = "X-AI-Inner-Secret";

    /**
     * AI 专属凭据配置项，无默认值；未配置时所有 AI 内部接口返回 403
     */
    String AI_INNER_AUTH_SECRET_KEY = "codeoj.ai-inner-auth-secret";
}