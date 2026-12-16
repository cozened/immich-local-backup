// SPDX-License-Identifier: AGPL-3.0-only
package archive

import (
 "context"
 "encoding/json"
 "fmt"
 "io"
 "net/http"
 "net/http/httptest"
 "os"
 "path/filepath"
 "strings"
 "testing"
 "time"

 "github.com/pixelunioneu/immich-archiver/internal/immich"
)

func TestILBRejectUnsafeNamesAndSymlinks(t *testing.T) {
 dir := t.TempDir()
 for _, name := range []string{"../escape.jpg", "folder/photo.jpg", `folder\photo.jpg`, ".hidden", "photo.jpg.json", "photo.jpg.part"} {
  if _, _, err := ResolveDestination(dir, name, "id"); err == nil { t.Fatalf("unsafe filename accepted: %q", name) }
 }
 if err := os.Symlink(t.TempDir(), filepath.Join(dir,"link")); err != nil { t.Fatal(err) }
 if _, _, err := ResolveDestination(filepath.Join(dir,"link"),"photo.jpg","id"); err == nil { t.Fatal("symlink directory accepted") }
 if err := os.Symlink(filepath.Join(dir,"missing"),filepath.Join(dir,"photo.jpg")); err != nil { t.Fatal(err) }
 if _, _, err := ResolveDestination(dir,"photo.jpg","id"); err == nil { t.Fatal("symlink file accepted") }
}

func TestILBRejectUnsafeTemplates(t *testing.T) {
 for _, template := range []string{"../{year}", "/{year}", `{year}\escape`} {
  if _, err := RenderPath(template,time.Now()); err == nil { t.Fatalf("unsafe template accepted: %s",template) }
 }
}

func TestILBChecksumMismatchNeverFinalized(t *testing.T) {
 dir := t.TempDir()
 fetch := func(ctx context.Context,id string)(io.ReadCloser,error){return io.NopCloser(strings.NewReader("damaged")),nil}
 err := DownloadToFile(context.Background(),fetch,"asset",dir,"photo.jpg",0,0,"AAAAAAAAAAAAAAAAAAAAAAAAAAA=")
 if err == nil { t.Fatal("checksum mismatch accepted") }
 if _, err := os.Stat(filepath.Join(dir,"photo.jpg")); !os.IsNotExist(err) { t.Fatal("invalid final file left behind") }
 if _, err := os.Stat(filepath.Join(dir,"photo.jpg.part")); !os.IsNotExist(err) { t.Fatal("failed partial file left behind") }
}

func TestILBOwnedSearchContinuesPastPartnerOnlyPage(t *testing.T) {
 const owner = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
 const partner = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"
 pages := 0
 server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
  if r.URL.Path == "/api/users/me" { fmt.Fprintf(w, `{"id":%q}`, owner); return }
  if r.URL.Path != "/api/search/metadata" { http.Error(w,"unexpected endpoint",400); return }
  var query struct { Page int `json:"page"` }
  if err := json.NewDecoder(r.Body).Decode(&query); err != nil { http.Error(w,"invalid query",400); return }
  pages++
  if query.Page == 1 {
   fmt.Fprintf(w, `{"assets":{"items":[{"id":"partner","ownerId":%q}],"nextPage":"2"}}`,partner)
  } else {
   fmt.Fprintf(w, `{"assets":{"items":[{"id":"own","ownerId":%q}],"nextPage":null}}`,strings.ToUpper(owner))
  }
 }))
 defer server.Close()
 client := immich.NewClient(server.URL,"synthetic-key")
 var seen []string
 err := client.SearchAssets(context.Background(),immich.SearchMetadataQuery{PersonalOwn:true},func(a *immich.Asset)error{ seen=append(seen,a.ID); return nil })
 if err != nil { t.Fatal(err) }
 if pages != 2 || len(seen) != 1 || seen[0] != "own" { t.Fatalf("wrong owned listing: pages=%d ids=%v",pages,seen) }
}

func TestILBOwnedSearchRejectsUnknownOwnerOrIdentity(t *testing.T) {
 const owner = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
 for _, test := range []struct{ name, identity, media string }{
  {"missing identity",`{}`,`{"ownerId":"`+owner+`"}`},
  {"invalid identity",`{"id":"invalid"}`,`{"ownerId":"`+owner+`"}`},
  {"missing owner",`{"id":"`+owner+`"}`,`{}`},
  {"null owner",`{"id":"`+owner+`"}`,`{"ownerId":null}`},
  {"invalid owner",`{"id":"`+owner+`"}`,`{"ownerId":"invalid"}`},
 } {
  t.Run(test.name,func(t *testing.T){
   server:=httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter,r *http.Request){
    if r.URL.Path=="/api/users/me" { fmt.Fprint(w,test.identity); return }
    fmt.Fprintf(w,`{"assets":{"items":[%s],"nextPage":null}}`,test.media)
   }))
   defer server.Close()
   client:=immich.NewClient(server.URL,"synthetic-key")
   called:=false
   err:=client.SearchAssets(context.Background(),immich.SearchMetadataQuery{PersonalOwn:true},func(a *immich.Asset)error{called=true; return nil})
   if err==nil || called { t.Fatalf("unknown ownership accepted: err=%v visited=%v",err,called) }
  })
 }
}
