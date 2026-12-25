# Who may do what

| Endpoint | anonymous | alice | bob | admin | Note |
|---|---|---|---|---|---|
| `GET /products` | allow | allow | allow | allow | The catalogue is public |
| `GET /orders` | deny | allow | allow | allow | Customers only see their own orders |
| `GET /orders/{alice_order}` | deny | allow | deny | allow | Only the owner and admins |
| `DELETE /users/{other_user}` | deny | deny | deny | allow | Admins only |
