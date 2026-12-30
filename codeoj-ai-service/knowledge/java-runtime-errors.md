# Java 运行时错误排查：数组越界、空指针、除零与栈溢出

## 常见运行时错误速查
- 数组越界 ArrayIndexOutOfBoundsException：循环条件写成 `i <= n` 访问大小为 n 的数组；下标由输入计算后未检查范围。
- 空指针 NullPointerException：对象数组只声明未初始化；Scanner 读取失败返回 null；对可能为 null 的变量（尤其字符串）调用 `equals`、`length` 等方法。
- 算术异常 ArithmeticException：整数除法或取模运算前未判断除数是否为 0，例如 `a / 0`、`a % 0`。
- 栈溢出 StackOverflowError：递归没有正确的终止条件，或递归深度过大。

## 数组越界 ArrayIndexOutOfBoundsException
- 循环条件写成 `i <= n` 去访问大小为 n 的数组（下标应为 `0` 到 `n-1`）。
- 用输入值直接作为下标，没有检查它是否在 `[0, length)` 范围内。
- 多组数据时数组未清空或长度未按当前组重新计算，导致使用了上一组的下标。

## 空指针 NullPointerException
- 对象数组只声明未初始化，例如 `Node[] nodes = new Node[n];` 后直接访问 `nodes[i].next`。
- 字符串为 null 时调用 `equals` 会抛出空指针；应把常量写在前面，如 `"abc".equals(str)`，或先判空。
- Scanner 没有读到预期数据时可能返回 null，使用读取结果前要检查。

## 除零 ArithmeticException
- 整数除法 `a / b` 和取模 `a % b` 在 `b == 0` 时抛出 ArithmeticException。
- 循环变量、输入值作为分母前，先判断是否为 0。

## 栈溢出 StackOverflowError
- 递归没有正确的终止条件，或递归深度超出栈限制。
- 检查递归出口是否可达，必要时改为迭代。

## 排查方法
1. 找到报错可能发生的行，检查下标边界、除数是否为 0 以及循环条件。
2. 检查每个对象在使用前是否已创建，尤其是数组元素和输入读取结果。
3. 构造最小边界输入（n=0、n=1、全相同元素）手工模拟。
