from fastapi import Depends, HTTPException, Request

from .intel import trusted_host


def refuse_other_sites(request: Request) -> None:
    if request.headers.get('sec-fetch-site', 'none') not in ('none', 'same-origin'):
        raise HTTPException(status_code=403, detail='only a page of this service may do this')


OWN_PAGES_ONLY = [Depends(trusted_host), Depends(refuse_other_sites)]
