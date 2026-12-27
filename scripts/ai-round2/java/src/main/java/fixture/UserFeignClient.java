package com.codeoj.codeojbackendserviceclient.service;

import com.codeoj.codeojbackendmodel.model.entity.User;
import javax.servlet.http.HttpServletRequest;

public interface UserFeignClient {
    User getLoginUser(HttpServletRequest request);
}
