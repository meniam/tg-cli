package daemon

import (
	"reflect"
	"testing"
	"time"

	"tg-cli/internal/rpc"
)

func TestMethodTimeoutsRegistered(t *testing.T) {
	d := &daemon{srv: rpc.NewServer(nil)}
	defer d.srv.Close()
	d.register()
	timeouts := reflect.ValueOf(d.srv).Elem().FieldByName("methodTimeouts")
	for method, want := range rpc.MethodTimeouts {
		got := timeouts.MapIndex(reflect.ValueOf(method))
		if !got.IsValid() || time.Duration(got.Int()) != want {
			t.Errorf("%s: timeout not registered as %s", method, want)
		}
	}
}
