"""身份域错误码(B1 样板;文本必须与既有 raise 逐字一致,测试依赖)。"""

MESSAGES = {
    "identity.user_not_found": "用户不存在",
    "identity.cannot_delete_self": "不能删除当前登录账户",
    "identity.cannot_delete_last_admin": "不能删除最后一个管理员账户",
}
