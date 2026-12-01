# imagepull

The `frontend` Deployment references an image tag that does not exist.

## What breaks

The kubelet cannot pull `busybox:1.38.99` because Docker Hub has no such tag. The container never starts and alternates between the waiting reasons `ErrImagePull` and `ImagePullBackOff`. The pod events show the registry response.

## Why

The busybox repository has no `1.38.99` tag. The intended release is `1.38.0`.

## Fix

Change the image to a tag that exists, such as `busybox:1.38.0`.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerImagePullFailing` |
| Root cause category | `image_not_found` |
| Key facts | `1.38.99` |

```sh
make scenario NAME=imagepull
```
