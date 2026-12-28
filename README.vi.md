# odoo-to-anything

Skill cho AI agent: chuyển nghiệp vụ của một module Odoo (POS, bán hàng, kho, module tự viết) sang React,
React Native, Flutter, Go hay ngôn ngữ khác **mà không làm sai nghiệp vụ**.

[English](README.md)

AI đọc code Odoo rồi viết lại thường đúng phần lớn, nhưng lệch một xu chỗ này, sót một luật chỗ kia. Skill này
không để AI tự chấm bài mình:

- **Sổ kê**: quét mã nguồn, liệt kê mọi chỗ có thể chứa luật (trường tính toán, ràng buộc, onchange, `raise`,
  phân quyền, điều kiện trong view và template, JavaScript và các bản vá). Mỗi dòng phải được port,
  để server lo, hoặc do chính bạn đồng ý bỏ.
- **Bản ghi**: chạy **Odoo thật** với hàng trăm đầu vào trên database nháp, lưu lại kết quả.
- **Cổng chặn**: bản mới nhận cùng đầu vào và phải ra cùng kết quả, kể cả những ca được giữ riêng.
  Lệch một xu, `false` thành `null` hay thiếu một lỗi đều bị từ chối.

Mỗi bản ghi gắn với một phiên bản Odoo và một bộ module. Odoo 19 và 20 có luật khác nhau thì ghi riêng từng bản rồi so.

## Cài đặt

```sh
git clone https://github.com/duchuynguyen93/odoo-to-anything.git
mkdir -p ~/.claude/skills
ln -s "$PWD/odoo-to-anything/skills/odoo-to-anything" ~/.claude/skills/odoo-to-anything
```

Rồi yêu cầu, ví dụ:

> Chuyển POS của Odoo 20 sang app React Native, giữ Odoo làm backend. Mã nguồn ở ~/odoo.

Cần có: mã nguồn đúng phiên bản Odoo và môi trường Python chạy được nó, PostgreSQL với database nháp (không bao giờ dùng
database thật đang chạy), Python 3.10 trở lên, Node 22.15 trở lên nếu ghi code JavaScript của Odoo.

Đã thử trên những phiên bản nào, giới hạn và giấy phép: xem [README tiếng Anh](README.md). Repo này theo giấy phép MIT và không
chứa mã của Odoo, nhưng bản port viết từ mã nguồn Odoo thường phải theo giấy phép của module gốc.
