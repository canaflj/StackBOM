module example.com/shop

go 1.22

require (
	github.com/gin-gonic/gin v1.9.0
	github.com/BurntSushi/toml v1.3.2
	github.com/dgrijalva/jwt-go v3.2.0+incompatible // old, see ticket
	example.com/shop/tools v0.0.0-00010101000000-000000000000
	git.acme.corp/team/ledger v1.4.0
	github.com/pkg/errors v0.9.1
)

require golang.org/x/net v0.0.0-20210226172049-e18ecbb05110 // indirect

replace example.com/shop/tools => ./tools

replace github.com/pkg/errors v0.9.1 => github.com/friendly-fork/errors v0.9.2

exclude github.com/gin-gonic/gin v1.8.0
