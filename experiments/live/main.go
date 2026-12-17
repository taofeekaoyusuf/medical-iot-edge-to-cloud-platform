// Local MQTT 3.1.1 load driver. No network destination is configurable.
// Each TLS connection gets its own fresh P-256 key and certificate.
package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"fmt"
	"io"
	"math/big"
	"net"
	"os"
	"strconv"
	"sync"
	"syscall"
	"time"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}
func read(name string) []byte {
	b, e := os.ReadFile(name)
	check(e)
	p, _ := pem.Decode(b)
	return p.Bytes
}
func field(s string) []byte { return append([]byte{byte(len(s) >> 8), byte(len(s))}, s...) }
func exchange(c net.Conn, kind byte, body, ack []byte) error {
	c.SetDeadline(time.Now().Add(20 * time.Second))
	packet := []byte{kind}
	for n := len(body); ; n /= 128 {
		b := byte(n % 128)
		if n >= 128 {
			b |= 128
		}
		packet = append(packet, b)
		if n < 128 {
			break
		}
	}
	if _, err := c.Write(append(packet, body...)); err != nil {
		return err
	}
	reply := make([]byte, len(ack))
	if _, err := io.ReadFull(c, reply); err != nil {
		return err
	}
	if !bytes.Equal(reply, ack) {
		return fmt.Errorf("unexpected MQTT response %x", reply)
	}
	return nil
}
func name(i int) string { return fmt.Sprintf("PUMP-%05d", i+1) }
func main() {
	ca, e := x509.ParseCertificate(read("ca.pem"))
	check(e)
	signer, e := x509.ParsePKCS8PrivateKey(read("ca.key"))
	check(e)
	pool := x509.NewCertPool()
	pool.AddCert(ca)
	limit, e := strconv.Atoi(os.Args[1])
	check(e)
	if limit != 100 && limit != 1000 && limit != 5000 && limit != 25000 && limit != 50000 {
		panic("invalid size")
	}
	conns := make([]net.Conn, limit)
	open := func(i int) error {
		key, e := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
		if e != nil {
			return e
		}
		t := &x509.Certificate{SerialNumber: big.NewInt(int64(i + 1)), Subject: pkix.Name{CommonName: name(i)}, NotBefore: time.Now().Add(-time.Minute), NotAfter: time.Now().Add(2 * time.Hour), KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}}
		der, e := x509.CreateCertificate(rand.Reader, t, ca, &key.PublicKey, signer)
		if e != nil {
			return e
		}
		// Reuse a source port only across distinct destination ports. Never bind a wildcard.
		dial := net.Dialer{Timeout: 10 * time.Second, LocalAddr: &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 32000 + i/10},
			Control: func(_, _ string, rc syscall.RawConn) error {
				var err error
				if e := rc.Control(func(fd uintptr) { err = syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_REUSEPORT, 1) }); e != nil {
					return e
				}
				return err
			}}
		c, e := tls.DialWithDialer(&dial, "tcp4", fmt.Sprintf("127.0.0.1:%d", 28000+i%10), &tls.Config{RootCAs: pool, ServerName: "localhost", MinVersion: tls.VersionTLS13, Certificates: []tls.Certificate{{Certificate: [][]byte{der}, PrivateKey: key}}})
		if e != nil {
			return e
		}
		c.NetConn().(*net.TCPConn).SetLinger(0)
		conns[i] = c
		return exchange(c, 16, append([]byte{0, 4, 'M', 'Q', 'T', 'T', 4, 2, 0, 0}, field(name(i))...), []byte{32, 2, 0, 0})
	}
	// A failed exchange aborts the run. There is no reconnect path to inflate counts.
	parallel := func(a, b int, op func(int) error) {
		var wg sync.WaitGroup
		for w := 0; w < 32; w++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				for i := a + w; i < b; i += 32 {
					if err := op(i); err != nil {
						panic(fmt.Errorf("%s: %w", name(i), err))
					}
				}
			}()
		}
		wg.Wait()
	}
	start := time.Now()
	prev := 0
	for _, n := range []int{100, 1000, 5000, 25000, 50000} {
		if n > limit {
			break
		}
		for a := prev; a < n; a += 100 {
			began := time.Now()
			parallel(a, min(a+100, n), open)
			time.Sleep(250*time.Millisecond - time.Since(began))
		}
		prev = n
		fmt.Println("connected", n, time.Since(start))
		rounds := 1
		if n >= 25000 {
			rounds = 3
		}
		for r := 1; r <= rounds; r++ {
			parallel(0, n, func(i int) error {
				topic := field("medical/v1/devices/" + name(i) + "/events")
				data := fmt.Sprintf(`{"device_id":"%s","checkpoint":%d,"round":%d}`, name(i), n, r)
				return exchange(conns[i], 50, append(append(topic, 0, byte(r)), data...), []byte{64, 2, 0, byte(r)})
			})
			fmt.Println("puback", n, r, time.Since(start))
			if rounds > 1 && r < rounds {
				time.Sleep(30 * time.Second)
			}
		}
		parallel(0, n, func(i int) error { return exchange(conns[i], 192, nil, []byte{208, 0}) })
		fmt.Println("pingresp", n, time.Since(start))
		time.Sleep(4 * time.Second)
	}
}
