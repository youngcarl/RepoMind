# RepoMind 官网

[在线访问](http://193.112.179.154/repomind/site/) · [在线互动演示](http://193.112.179.154/repomind/)

独立的静态页面。直接打开 `index.html` 即可体验，也可在仓库根目录运行 `python -m http.server 8080 --bind 127.0.0.1`，打开 <http://127.0.0.1:8080/site/>。这里不运行模型、接收密钥或读取本机工作区。线上 `/repomind/site/` 的案例链接指向同站 `/repomind/`，本地则指向 `../demo/index.html`。

- `water.js`：Canvas 2D 生成纹理、三层浮动玻璃、按行扰动的实时倒影。页面隐藏或画面离开视口时暂停，支持减少动效。
- `site.js`：滚动联动、图片放大、服务商选择、双语帮助和搜索。更新发行版本时同步修改 HTML 中的版本标识及下载链接。
- `lake.webp` 是为本项目生成的山湖场景。品牌图标来源及许可见 [NOTICE](icons/NOTICE.txt)，各商标归其权利人所有。产品界面来自本项目工作台及评审演示。

浏览器回归：在仓库根目录运行 `npm --prefix qa ci` 后执行 `node qa/site.cjs`（需本机 Chrome），可追加已部署站点 URL。检查安装包链接与版本、动效暂停、减少动效偏好、语言、搜索、截图放大及窄屏适配。
